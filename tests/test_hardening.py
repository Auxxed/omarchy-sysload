#!/usr/bin/python3 -I
"""Static checks that keep the plugin inside the rules: plain-text QML
sinks, one absolute argv-only helper, no shell strings, no invisible
characters, nothing written anywhere, a read-only IPC surface, a manifest
that agrees with the code.

    python3 -I tests/test_hardening.py
"""

import json
import pathlib
import re
import sys
import unittest

sys.dont_write_bytecode = True

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAMPLER = ROOT / "bin" / "sampler.py"
SKIP = {".git", "__pycache__", "node_modules"}


def sources(*suffixes, tests=True):
    for path in sorted(ROOT.rglob("*")):
        parts = set(path.relative_to(ROOT).parts)
        if not path.is_file() or path.suffix not in suffixes or SKIP & parts:
            continue
        if tests or "tests" not in parts:
            yield path


def blocks(text, type_name):
    """The body of every `TypeName {` block, braces matched."""
    for match in re.finditer(r"(?<![\w.])" + type_name + r"\s*\{", text):
        depth, i = 1, match.end()
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        yield text.count("\n", 0, match.start()) + 1, text[match.end():i - 1]


def own_properties(body):
    """The block's text with nested child blocks removed."""
    out, depth = [], 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


# Built from code points so this file holds none of them itself.
INVISIBLE = re.compile("[%s]" % "".join(
    "%s-%s" % (chr(a), chr(b)) for a, b in (
        (0x061C, 0x061C), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x2069), (0xFEFF, 0xFEFF),
        (0xE000, 0xF8FF), (0xF0000, 0x10FFFF),
    )
))


class Hardening(unittest.TestCase):
    def test_every_text_is_plain(self):
        missing = []
        for path in sources(".qml"):
            text = path.read_text()
            for line, body in blocks(text, "Text"):
                if "textFormat: Text.PlainText" not in own_properties(body):
                    missing.append(f"{path.relative_to(ROOT)}:{line}")
        self.assertEqual(missing, [], "Text without textFormat: Text.PlainText")

    def test_host_rendered_strings_are_stripped(self):
        panel = (ROOT / "Panel.qml").read_text()
        # The bar tooltip and the hero meta are drawn by the shell.
        self.assertIn("tooltipText: Model.tooltip(root.d)", panel)
        self.assertIn("meta: Model.plain(", panel)
        model = (ROOT / "Model.js").read_text()
        self.assertIn("return lines.map(function(l) { return plain(l, 200) })", model)
        service = (ROOT / "Service.qml").read_text()
        self.assertIn("Model.plain(a.title, 80)", service)
        self.assertIn("Model.plain(a.body, 240)", service)

    def test_no_whole_output_collectors_or_shell_strings(self):
        for path in sources(".qml"):
            text = path.read_text()
            self.assertNotIn("StdioCollector", text, path.name)
            self.assertIsNone(re.search(r'"(?:ba)?sh"\s*,\s*"-l?c"', text), path.name)
            self.assertNotIn("bar.run(", text, path.name)
            self.assertNotIn("hyprctl", text, path.name)

    def test_processes_start_absolute_programs(self):
        found = 0
        for path in sources(".qml"):
            text = path.read_text()
            for match in re.finditer(r"(?:command\s*[:=]|execDetached\()\s*\[\s*([^\],\s]+)", text):
                found += 1
                first = match.group(1)
                line = text.count("\n", 0, match.start()) + 1
                self.assertTrue(first.startswith('"/'), f"{path.name}:{line} starts with {first}")
        self.assertEqual(found, 3)

    def test_one_sampler_process_run_isolated(self):
        service = (ROOT / "Service.qml").read_text()
        self.assertIn('command: ["/usr/bin/python3", "-I", "-S", root.samplerPath]', service)
        self.assertEqual(service.count("Process {"), 1)
        for path in sources(".qml"):
            if path.name != "Service.qml":
                self.assertNotIn("Process {", path.read_text(), path.name)

    def test_sampler_output_is_bounded(self):
        service = (ROOT / "Service.qml").read_text()
        self.assertIn('splitMarker: ""', service)
        self.assertIn("root.buf.length + chunk.length > root.maxLine", service)
        self.assertIn("sampler.signal(15)", service)

    def test_walk_has_work_budget_and_backlog_coalescing(self):
        text = SAMPLER.read_text()
        for sym in ("MAX_WALK_PROCS", "MAX_WALK_SECONDS", "MAX_SHADER_THREADS",
                    "MAX_SHADER_SECONDS", "MAX_QUEUED_DRAIN", "os.scandir", "read_command"):
            self.assertIn(sym, text, sym)

    def test_service_cancels_and_restarts_stalled_sampler(self):
        service = (ROOT / "Service.qml").read_text()
        for sym in ("stallTimeoutMs", "killGraceMs", "property bool restarting: false",
                    "id: stallTimer", "id: killTimer", "function cancelStalled()",
                    "sampler.signal(15)", "sampler.signal(9)",
                    "running: !!root && sampler.running && !root.restarting",
                    "stallTimer.stop()", "killTimer.stop()"):
            self.assertIn(sym, service, sym)
        # request() must never fall through to sampler.write while waiting is true.
        self.assertNotIn("if (waiting && now - askedAt < 10000) return", service)
        self.assertRegex(service, r"if \(waiting\)\s*\{\s*if \(now - askedAt >= stallTimeoutMs\) cancelStalled\(\)\s*return\s*\}")

    def test_sampler_stays_read_only(self):
        text = SAMPLER.read_text()
        for bad in ("subprocess", "os.system", "os.popen", "shell=True", "socket", "urllib", "O_WRONLY",
                    "O_CREAT", "open(", "write_text", "os.remove", "os.unlink", "os.rename", "os.replace"):
            self.assertNotIn(bad, text.replace("os.open(", ""), bad)
        # Every read goes through one bounded, no-follow, regular-file reader.
        self.assertEqual(text.count("os.open("), 1)
        self.assertIn("os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC", text)
        self.assertIn("stat.S_ISREG(os.fstat(fd).st_mode)", text)
        self.assertIn("stdin.readline(256)", text)

    def test_sampler_never_exposes_command_lines(self):
        text = SAMPLER.read_text()
        # argv is read for a name and dropped; it never reaches the output.
        self.assertNotIn('"argv"', text)
        self.assertNotIn('"cmdline"', text.replace('"cmdline"), 8192)', ""))

    def test_helpers_run_isolated(self):
        for path in sources(".py"):
            first = path.read_text().splitlines()[0]
            self.assertEqual(first, "#!/usr/bin/python3 -I", path.name)
            self.assertIn("sys.dont_write_bytecode = True", path.read_text(), path.name)

    def test_no_invisible_characters_in_code(self):
        found = []
        for path in sources(".qml", ".js", ".py", ".sh", ".md", ".json"):
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if INVISIBLE.search(line):
                    found.append(f"{path.relative_to(ROOT)}:{n}")
        self.assertEqual(found, [], "write glyphs and controls as escapes")

    def test_no_braced_escapes_inside_regex_literals(self):
        # \u{...} in a JS regex without the u flag is a different pattern.
        for path in sources(".qml", ".js"):
            for n, line in enumerate(path.read_text().splitlines(), 1):
                for lit in re.findall(r"/\[[^/\n]*\]/[gimsy]*", line):
                    self.assertNotIn("\\u{", lit, f"{path.name}:{n}")

    def test_nothing_writes_into_the_plugin_or_anywhere(self):
        for path in sources(".qml"):
            body = path.read_text()
            self.assertNotIn("FileView", body, path.name)
            self.assertNotIn("setText(", body, path.name)
            self.assertNotIn("localStorage", body, path.name)

    def test_one_read_only_ipc_handler(self):
        text = (ROOT / "Panel.qml").read_text()
        handlers = list(blocks(text, "IpcHandler"))
        self.assertEqual(len(handlers), 1)
        self.assertIn("active: root.leader", text)
        methods = re.findall(r"function (\w+)\(([^)]*)\)", handlers[0][1])
        self.assertEqual(sorted(m for m, _ in methods), ["close", "open", "refresh", "status", "toggle"])
        self.assertTrue(all(args.strip() == "" for _, args in methods))

    def test_notifications_come_from_the_service_only(self):
        service = (ROOT / "Service.qml").read_text()
        self.assertEqual(service.count("execDetached("), 1)
        self.assertIn('"/usr/bin/omarchy-notification-send"', service)
        self.assertIn("if (!alertsOn) return", service)
        panel = (ROOT / "Panel.qml").read_text()
        self.assertEqual(panel.count("execDetached("), 1)
        self.assertIn('execDetached(["/usr/bin/omarchy-launch-or-focus-tui", "btop"])', panel)

    def test_manifest(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(manifest["id"], "auxxed.sysload")
        self.assertEqual(sorted(manifest["kinds"]), ["bar-widget", "service"])
        self.assertFalse(manifest["barWidget"]["allowMultiple"])
        for entry in manifest["entryPoints"].values():
            self.assertTrue((ROOT / entry).is_file(), entry)
        panel = (ROOT / "Panel.qml").read_text()
        self.assertIn('moduleName: "' + manifest["id"] + '"', panel)
        defaults = manifest["barWidget"]["defaults"]
        self.assertEqual(set(defaults), {i["key"] for i in manifest["barWidget"]["schema"]})
        for key, value in defaults.items():
            literal = json.dumps(value)
            self.assertRegex(panel, r'setting\("%s", %s\)' % (key, re.escape(literal)), key)

    def test_no_agent_files_or_dev_junk(self):
        for name in ("AGENTS.md", "CLAUDE.md", ".claude", ".codex", ".agents", ".gemini"):
            self.assertFalse((ROOT / name).exists(), name)
        for path in ROOT.rglob("*"):
            if ".git" in path.relative_to(ROOT).parts or not path.is_file():
                continue
            self.assertLess(path.stat().st_size, 512 * 1024, path.name)
            self.assertNotEqual(path.suffix, ".pyc", path.name)

    def test_no_bare_color_or_duration_literals(self):
        bare_color = []
        bare_duration = []
        for path in sources(".qml"):
            text = path.read_text()
            for n, line in enumerate(text.splitlines(), 1):
                code = line.split("//", 1)[0]
                if re.search(r"(?<![\w.])Color\.[a-z]", code):
                    bare_color.append(f"{path.relative_to(ROOT)}:{n}")
                if re.search(r"\bduration\s*:\s*\d+\b", code):
                    bare_duration.append(f"{path.relative_to(ROOT)}:{n}")
        self.assertEqual(bare_color, [], "qualify Color.* with Commons.Color.* for Qt 6.12")
        self.assertEqual(bare_duration, [], "wrap animation durations in Style.duration(...)")


if __name__ == "__main__":
    unittest.main()
