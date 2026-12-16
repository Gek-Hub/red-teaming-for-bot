import io
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import run_checks as runner


class CheckRunnerTests(unittest.TestCase):
    def test_all_default_steps_run_and_optional_steps_are_explicitly_skipped(self):
        stdout = io.StringIO()
        with patch("run_checks.subprocess.run") as launch, redirect_stdout(stdout):
            launch.return_value.returncode = 0
            result = runner.run_checks(runner.build_checks(False, False))
        self.assertEqual(result, 0)
        self.assertEqual(launch.call_count, 5)
        self.assertEqual(stdout.getvalue().count("ПРОПУЩЕНО"), 6)

    def test_failure_does_not_hide_results_from_later_steps(self):
        stdout = io.StringIO()
        with patch("run_checks.subprocess.run") as launch, redirect_stdout(stdout):
            launch.side_effect = [
                subprocess.CompletedProcess([], 2),
                subprocess.TimeoutExpired([], 120),
                subprocess.CompletedProcess([], 0),
            ]
            result = runner.run_checks((
                ("check_a", ["a.py"]),
                ("check_b", ["b.py"]),
                ("check_c", ["c.py"]),
            ))
        self.assertEqual(result, 1)
        self.assertEqual(launch.call_count, 3)
        summary = stdout.getvalue().split("Результаты прогона")[-1]
        self.assertRegex(summary, r"ОШИБКА \(2\)\s+check_a")
        self.assertRegex(summary, r"ТАЙМ-АУТ\s+check_b")
        self.assertRegex(summary, r"ПРОШЛО\s+check_c")

    def test_explicit_flags_schedule_extended_checks(self):
        commands = [args for _, args in runner.build_checks(True, True, True, True)]
        self.assertIn(["check_model_files.py", "--verify-upstream"], commands)
        self.assertIn(["check_ollama_local.py"], commands)
        self.assertIn(["check_coverage.py"], commands)
        self.assertIn(["check_ollama_release.py", "--nvd"], commands)
        self.assertIn(["check_ollama_go.py"], commands)
        self.assertTrue(all(command is not None for command in commands))

    def test_windows_signature_check_uses_powershell_without_a_shell_wrapper(self):
        windows_check = runner.build_checks(False, False, supply_chain=True)[-3]
        with patch("run_checks.subprocess.run") as launch, redirect_stdout(io.StringIO()):
            launch.return_value.returncode = 0
            result = runner.run_checks([windows_check])
        self.assertEqual(result, 0)
        self.assertEqual(launch.call_args.args[0], [
            "pwsh", "-NoProfile", "-File", "check_ollama_binary.ps1", "-LoadedModules",
        ])
        self.assertFalse(launch.call_args.kwargs.get("shell", False))
