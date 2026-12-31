import importlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from sapphire.cli.sapphire import (
  _collect_sp_watch_files,
  _prepare_exec_env,
  _run_dev_watcher,
  main,
)
from testing.test_utils import suppress_output


class SapphireCLITest(unittest.TestCase):

  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.sp_file = os.path.join(self.temp_dir.name, "test.sp")
    with open(self.sp_file, "w", encoding="utf-8") as f:
      f.write("export {\n  x,\n}\nlet x: int = 42;\n")

  def tearDown(self):
    self.temp_dir.cleanup()

  def test_build_subcommand(self):
    py_file = os.path.join(self.temp_dir.name, "output.py")
    test_args = ["sapphire", "build", self.sp_file, "-o", py_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()
    self.assertTrue(os.path.exists(py_file))

  def test_build_subcommand_lua(self):
    lua_file = os.path.join(self.temp_dir.name, "output.lua")
    map_file = lua_file + ".map"
    test_args = ["sapphire", "build", self.sp_file, "-t", "lua", "-o", lua_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()
    self.assertTrue(os.path.exists(lua_file))
    self.assertTrue(os.path.exists(map_file))

  def test_build_subcommand_lua_no_sourcemap(self):
    lua_file = os.path.join(self.temp_dir.name, "output_nosm.lua")
    map_file = lua_file + ".map"
    test_args = ["sapphire", "build", self.sp_file, "-t", "lua", "-o", lua_file, "--no_sourcemap"]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()
    self.assertTrue(os.path.exists(lua_file))
    self.assertFalse(os.path.exists(map_file))

  def test_build_file_not_found(self):
    non_existent = os.path.join(self.temp_dir.name, "does_not_exist.sp")
    test_args = ["sapphire", "build", non_existent]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_test_subcommand(self):
    test_args = ["sapphire", "test", self.sp_file]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 0)

  def test_run_file_not_found(self):
    non_existent = os.path.join(self.temp_dir.name, "does_not_exist.sp")
    test_args = ["sapphire", "run", non_existent]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_run_subcommand_lua(self):
    test_args = ["sapphire", "run", self.sp_file, "-t", "lua"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.cli.sapphire._find_lua_binary", return_value="/usr/bin/lua"):
        with patch("subprocess.run") as mock_run:
          mock_run.return_value.returncode = 0
          with self.assertRaises(SystemExit) as cm:
            with suppress_output():
              main()
          self.assertEqual(cm.exception.code, 0)
          mock_run.assert_called_once()

  def test_run_subcommand_lua_not_found(self):
    test_args = ["sapphire", "run", self.sp_file, "-t", "lua"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.cli.sapphire._find_lua_binary", return_value=None):
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            main()
        self.assertEqual(cm.exception.code, 1)

  def test_shortcut_invocation(self):
    test_args = ["sapphire", self.sp_file]
    with patch.object(sys, "argv", test_args):
      with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            main()
        self.assertEqual(cm.exception.code, 0)
        mock_run.assert_called_once()

  def test_no_args_prints_help(self):
    test_args = ["sapphire"]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()

  def test_game_loop_sample_execution(self):
    game_loop_sp = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "../../samples/game_loop.sp")
    )
    self.assertTrue(os.path.exists(game_loop_sp))

    test_args = ["sapphire", "run", game_loop_sp]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 0)

  def test_no_sys_path_mutation_on_import(self):
    """Ensures importing src/cli/sapphire.py does not mutate sys.path."""
    src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    original_path = [p for p in sys.path if p != src_dir]
    with patch.object(sys, "path", list(original_path)):
      import sapphire.cli.sapphire as sapphire_cli

      importlib.reload(sapphire_cli)
      self.assertEqual(sys.path, original_path)

  def test_isolated_pythonpath_execution(self):
    """Verifies that running sapphire CLI without PYTHONPATH succeeds without ModuleNotFoundError."""
    repo_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "../..")
    )
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)

    res = subprocess.run(
        [sys.executable, "-m", "sapphire.cli.sapphire", "build", self.sp_file],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
    )
    self.assertEqual(res.returncode, 0)
    self.assertNotIn("ModuleNotFoundError", res.stderr)

  def test_lsp_subcommand(self):
    """Verifies that `sapphire lsp` invokes the LSP server entrypoint."""
    test_args = ["sapphire", "lsp"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.lsp.server.main") as mock_lsp_main:
        main()
        mock_lsp_main.assert_called_once()

  def test_lsp_subcommand_with_debounce_ms(self):
    """Verifies that `sapphire lsp --debounce-ms` forwards the delay."""
    test_args = ["sapphire", "lsp", "--debounce-ms", "75"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.lsp.server.main") as mock_lsp_main:
        main()
        mock_lsp_main.assert_called_once_with(debounce_ms=75.0)

  def test_build_subcommand_love2d(self):
    lua_file = os.path.join(self.temp_dir.name, "output_love.lua")
    test_args = ["sapphire", "build", self.sp_file, "-t", "love2d", "-o", lua_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()
    self.assertTrue(os.path.exists(lua_file))

  def test_build_subcommand_dev_mode(self):
    lua_file = os.path.join(self.temp_dir.name, "output_dev.lua")
    test_args = ["sapphire", "build", self.sp_file, "-t", "lua", "--dev", "-o", lua_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()
    self.assertTrue(os.path.exists(lua_file))
    with open(lua_file) as f:
      content = f.read()
    self.assertIn("_SP_DEV_WATCHER", content)

  def test_run_subcommand_love2d(self):
    test_args = ["sapphire", "run", self.sp_file, "-t", "love2d"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.cli.sapphire._find_love_binary", return_value="/usr/local/bin/love"):
        with patch("subprocess.run") as mock_run:
          mock_run.return_value.returncode = 0
          with self.assertRaises(SystemExit) as cm:
            with suppress_output():
              main()
          self.assertEqual(cm.exception.code, 0)
          mock_run.assert_called_once()

  def test_run_subcommand_love2d_not_found(self):
    test_args = ["sapphire", "run", self.sp_file, "-t", "love2d"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.cli.sapphire._find_love_binary", return_value=None):
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            main()
        self.assertEqual(cm.exception.code, 1)

  def test_run_subcommand_dev_mode_invokes_watcher(self):
    test_args = ["sapphire", "run", self.sp_file, "--dev"]
    with patch.object(sys, "argv", test_args):
      with patch("sapphire.cli.sapphire._run_dev_watcher") as mock_watcher:
        with suppress_output():
          main()
        mock_watcher.assert_called_once()

  def test_run_subcommand_love2d_dev_mode_invokes_watcher(self):
    test_args = ["sapphire", "run", self.sp_file, "-t", "love2d", "--dev"]
    with patch.object(sys, "argv", test_args):
      with patch("shutil.which", return_value="/usr/local/bin/love"):
        with patch("sapphire.cli.sapphire._run_dev_watcher") as mock_watcher:
          with suppress_output():
            main()
          mock_watcher.assert_called_once()

  def test_collect_sp_watch_files(self):
    files = _collect_sp_watch_files(self.sp_file)
    self.assertIn(os.path.realpath(self.sp_file), files)

    # Test OSError handling when reading mtime
    with patch("pathlib.Path.stat", side_effect=OSError("Permission denied")):
      files_err = _collect_sp_watch_files(self.sp_file)
      self.assertEqual(files_err, {})

  def test_run_dev_watcher_love2d_process_exit(self):
    proc = MagicMock()
    proc.poll.return_value = 0
    proc.returncode = 0
    with patch("subprocess.Popen", return_value=proc):
      with patch("time.sleep"):
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            _run_dev_watcher(self.sp_file, "out.lua", "love2d", True, ["love", "."])
        self.assertEqual(cm.exception.code, 0)

  def test_run_dev_watcher_file_change_and_restart(self):
    proc1 = MagicMock()
    proc1.poll.side_effect = [None, None, None]
    proc1.wait.side_effect = subprocess.TimeoutExpired(["python", "out.py"], 1.0)
    proc2 = MagicMock()
    proc2.poll.return_value = 0
    with patch("subprocess.Popen", side_effect=[proc1, proc2]):
      with patch("time.sleep", side_effect=[None, KeyboardInterrupt]):
        with patch("sapphire.cli.sapphire.transpile_file") as mock_transpile:
          with patch("sapphire.cli.sapphire._collect_sp_watch_files", side_effect=[
              {self.sp_file: 1.0},
              {self.sp_file: 2.0},
              {self.sp_file: 2.0},
          ]):
            with self.assertRaises(SystemExit) as cm:
              with suppress_output():
                _run_dev_watcher(self.sp_file, "out.py", "python", False, ["python", "out.py"])
            self.assertEqual(cm.exception.code, 0)
            mock_transpile.assert_called_once()
            proc1.terminate.assert_called()
            proc1.kill.assert_called()

  def test_run_dev_watcher_compilation_error_and_shutdown(self):
    proc = MagicMock()
    proc.poll.return_value = 0
    with patch("subprocess.Popen", return_value=proc):
      with patch("time.sleep", side_effect=[None, KeyboardInterrupt]):
        with patch("sapphire.cli.sapphire.transpile_file", side_effect=RuntimeError("Compilation error")):
          with patch("sapphire.cli.sapphire._collect_sp_watch_files", side_effect=[
              {self.sp_file: 1.0},
              {self.sp_file: 2.0},
          ]):
            with self.assertRaises(SystemExit) as cm:
              with suppress_output():
                _run_dev_watcher(self.sp_file, "out.py", "python", False, ["python", "out.py"])
            self.assertEqual(cm.exception.code, 0)

  def test_run_dev_watcher_love2d_file_change_marker(self):
    proc = MagicMock()
    proc.poll.side_effect = [None, None]
    proc.returncode = 0
    with patch("subprocess.Popen", return_value=proc):
      with patch("time.sleep", side_effect=[None, KeyboardInterrupt]):
        with patch("sapphire.cli.sapphire.transpile_file") as mock_transpile:
          with patch("sapphire.cli.sapphire._collect_sp_watch_files", side_effect=[
              {self.sp_file: 1.0},
              {self.sp_file: 2.0},
          ]):
            out_lua = os.path.join(self.temp_dir.name, "main.lua")
            with self.assertRaises(SystemExit) as cm:
              with suppress_output():
                _run_dev_watcher(self.sp_file, out_lua, "love2d", False, ["love", "."])
            self.assertEqual(cm.exception.code, 0)
            mock_transpile.assert_called_once()
            marker_path = os.path.join(self.temp_dir.name, ".sapphire_reload")
            self.assertTrue(os.path.exists(marker_path))
            with open(marker_path, encoding="utf-8") as f:
              self.assertEqual(f.read().strip(), "main.lua")

  def test_run_dev_watcher_love2d_marker_symlinked_output_dir(self):
    """Verifies .sapphire_reload writes clean relative filename when output dir is symlinked."""
    real_dir = os.path.join(self.temp_dir.name, "real_out")
    link_dir = os.path.join(self.temp_dir.name, "link_out")
    os.makedirs(real_dir)
    os.symlink(real_dir, link_dir)

    proc = MagicMock()
    proc.poll.side_effect = [None, None]
    proc.returncode = 0
    with patch("subprocess.Popen", return_value=proc):
      with patch("time.sleep", side_effect=[None, KeyboardInterrupt]):
        with patch("sapphire.cli.sapphire.transpile_file") as mock_transpile:
          with patch(
            "sapphire.cli.sapphire._collect_sp_watch_files",
            side_effect=[{self.sp_file: 1.0}, {self.sp_file: 2.0}],
          ):
            out_lua = os.path.join(link_dir, "main.lua")
            with self.assertRaises(SystemExit) as cm:
              with suppress_output():
                _run_dev_watcher(
                  self.sp_file, out_lua, "love2d", False, ["love", "."]
                )
            self.assertEqual(cm.exception.code, 0)
            mock_transpile.assert_called_once()
            marker_path = os.path.join(real_dir, ".sapphire_reload")
            self.assertTrue(os.path.exists(marker_path))
            with open(marker_path, encoding="utf-8") as f:
              content = f.read().strip()
            self.assertEqual(content, "main.lua")
            self.assertNotIn("..", content)

  def test_run_dev_watcher_keyboard_interrupt_timeout(self):
    proc = MagicMock()
    proc.poll.return_value = None
    proc.wait.side_effect = subprocess.TimeoutExpired(["python", "out.py"], 1.0)
    with patch("subprocess.Popen", return_value=proc):
      with patch("time.sleep", side_effect=KeyboardInterrupt):
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            _run_dev_watcher(self.sp_file, "out.py", "python", False, ["python", "out.py"])
        self.assertEqual(cm.exception.code, 0)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()

  def test_find_love_binary_lookup(self):
    from sapphire.cli.sapphire import _find_love_binary

    with patch.dict(os.environ, {}, clear=True):
      # 1. When shutil.which finds love
      with patch("shutil.which", return_value="/usr/local/bin/love"):
        self.assertEqual(_find_love_binary(), "/usr/local/bin/love")

      # 2. When shutil.which fails but macOS App bundle exists
      with patch("shutil.which", return_value=None):
        with patch(
          "pathlib.Path.is_file",
          autospec=True,
          side_effect=lambda p: (
            str(p) == "/Applications/love.app/Contents/MacOS/love"
          ),
        ):
          with patch("os.access", return_value=True):
            self.assertEqual(
              _find_love_binary(), "/Applications/love.app/Contents/MacOS/love"
            )

      # 3. When nothing exists
      with patch("shutil.which", return_value=None):
        with patch("pathlib.Path.is_file", return_value=False):
          self.assertIsNone(_find_love_binary())

    # 4. LOVE_BIN direct file path takes precedence over PATH
    with tempfile.TemporaryDirectory() as tmp:
      custom_love = os.path.join(tmp, "custom_love")
      with open(custom_love, "w", encoding="utf-8") as fh:
        fh.write("")
      with patch.dict(os.environ, {"LOVE_BIN": custom_love}, clear=True):
        with patch("shutil.which", return_value="/usr/local/bin/love"):
          self.assertEqual(_find_love_binary(), custom_love)

    # 5. LOVE_BIN command name resolved via shutil.which
    with patch.dict(os.environ, {"LOVE_BIN": "my-love"}, clear=True):
      with patch(
        "shutil.which",
        side_effect=lambda n: "/opt/bin/my-love" if n == "my-love" else None,
      ):
        self.assertEqual(_find_love_binary(), "/opt/bin/my-love")

    # 6. Windows env roots (ProgramFiles / LOCALAPPDATA) and win32 fallbacks
    with tempfile.TemporaryDirectory() as tmp:
      win_exe = os.path.join(tmp, "Programs", "LOVE", "love.exe")
      os.makedirs(os.path.dirname(win_exe), exist_ok=True)
      with open(win_exe, "w", encoding="utf-8") as fh:
        fh.write("")
      with (
        patch.dict(
          os.environ,
          {"LOCALAPPDATA": tmp, "ProgramFiles": os.path.join(tmp, "PF")},
          clear=True,
        ),
        patch("shutil.which", return_value=None),
        patch("sys.platform", "win32"),
      ):
        self.assertEqual(_find_love_binary(), win_exe)

    with (
      patch.dict(os.environ, {}, clear=True),
      patch("shutil.which", return_value=None),
      patch("sys.platform", "win32"),
      patch(
        "pathlib.Path.is_file",
        autospec=True,
        side_effect=lambda p: str(p) == r"C:\Program Files\LOVE\love.exe",
      ),
    ):
      self.assertEqual(_find_love_binary(), r"C:\Program Files\LOVE\love.exe")

  def test_find_lua_binary_lookup(self):
    from sapphire.cli.sapphire import _find_lua_binary
    # 1. When shutil.which finds lua
    with patch("shutil.which", return_value="/usr/bin/lua"):
      self.assertEqual(_find_lua_binary(), "/usr/bin/lua")

    # 2. When shutil.which fails but fallback exists
    with patch("shutil.which", return_value=None):
      with patch("pathlib.Path.is_file", autospec=True, side_effect=lambda p: str(p) == "/opt/homebrew/bin/lua"):
        with patch("os.access", return_value=True):
          self.assertEqual(_find_lua_binary(), "/opt/homebrew/bin/lua")

    # 3. When nothing exists
    with patch("shutil.which", return_value=None):
      with patch("pathlib.Path.is_file", return_value=False):
        self.assertIsNone(_find_lua_binary())

  def test_run_stdlib_named_file_prefixes_temp_output(self):
    """Verifies `sapphire run types.sp` prefixes temp output to avoid Python
    stdlib module shadowing on sys.path[0].
    """
    types_sp = os.path.join(self.temp_dir.name, "types.sp")
    with open(types_sp, "w", encoding="utf-8") as f:
      f.write("enum Kind { A, B }\nfunc main() { let k = Kind.A; }\n")
    recorded_cmds: list[list[str]] = []
    orig_run = subprocess.run

    def capture_run(cmd, *args, **kwargs):
      recorded_cmds.append(list(cmd))
      return orig_run(cmd, *args, **kwargs)

    with patch("subprocess.run", side_effect=capture_run):
      with patch.object(sys, "argv", ["sapphire", "run", types_sp]):
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            main()
    self.assertEqual(cm.exception.code, 0)
    self.assertEqual(len(recorded_cmds), 1)
    self.assertTrue(
      os.path.basename(recorded_cmds[0][1]).startswith("_sp_run_types")
    )

  def test_parse_subcommand_success(self):
    test_args = ["sapphire", "parse", self.sp_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()

  def test_parse_subcommand_file_not_found(self):
    test_args = ["sapphire", "parse", "non_existent_file.sp"]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_parse_subcommand_syntax_error(self):
    bad_sp = os.path.join(self.temp_dir.name, "bad_syntax.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")
    test_args = ["sapphire", "parse", bad_sp]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_dump_ast_subcommand_success(self):
    test_args = ["sapphire", "dump-ast", self.sp_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()

  def test_dump_ast_subcommand_file_not_found(self):
    test_args = ["sapphire", "dump-ast", "non_existent_file.sp"]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_dump_ast_subcommand_syntax_error(self):
    bad_sp = os.path.join(self.temp_dir.name, "bad_ast.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")
    test_args = ["sapphire", "dump-ast", bad_sp]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_dump_mir_subcommand_text_and_json(self):
    from sapphire.mir import (
      AssignStmt,
      BasicBlock,
      ConstOperand,
      IntConst,
      IntType,
      LocalDecl,
      Lvalue,
      MirFunction,
      MirProgram,
      NormalFunc,
      ReturnTerm,
      UseRvalue,
      dumps_mir_json,
    )

    prog = MirProgram(
      types=(IntType(),),
      functions=(
        MirFunction(
          id=0,
          name="answer",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(LocalDecl(id=0, name=None, type_id=0, mutable=True),),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UseRvalue(ConstOperand(IntConst(42), type_id=0)),
                ),
              ),
              terminator=ReturnTerm(),
            ),
          ),
        ),
      ),
    )
    mir_file = os.path.join(self.temp_dir.name, "answer.smir.json")
    with open(mir_file, "w", encoding="utf-8") as f:
      f.write(dumps_mir_json(prog))

    buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "dump-mir", mir_file]):
      with redirect_stdout(buf):
        main()
    self.assertIn("mir_version 0.1.0;", buf.getvalue())
    self.assertIn("func answer(): int {", buf.getvalue())

    json_buf = io.StringIO()
    with patch.object(
      sys, "argv", ["sapphire", "dump-mir", "--json", mir_file]
    ):
      with redirect_stdout(json_buf):
        main()
    self.assertIn('"schema_version": "0.1.0"', json_buf.getvalue())

  def test_dump_mir_subcommand_errors(self):
    with patch.object(
      sys, "argv", ["sapphire", "dump-mir", "missing.smir.json"]
    ):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

    bad_mir = os.path.join(self.temp_dir.name, "bad.smir.json")
    with open(bad_mir, "w", encoding="utf-8") as f:
      f.write('{"schema_version": "bad", "types": [], "type_defs": [], "globals": [], "init_globals": null, "functions": [], "entry_point": null}')
    with patch.object(sys, "argv", ["sapphire", "dump-mir", bad_mir]):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

    scalar_sp = os.path.join(self.temp_dir.name, "scalar_mir.sp")
    with open(scalar_sp, "w", encoding="utf-8") as f:
      f.write("func add(a: int, b: int): int { return a + b; }\n")
    buf_sp = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "dump-mir", scalar_sp]):
      with redirect_stdout(buf_sp):
        main()
    self.assertIn("func add(_1: int, _2: int): int {", buf_sp.getvalue())

    bad_sp = os.path.join(self.temp_dir.name, "bad_mir_syntax.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("func broken( {\n")
    with patch.object(sys, "argv", ["sapphire", "dump-mir", bad_sp]):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_check_subcommand_success(self):
    test_args = ["sapphire", "check", self.sp_file]
    with patch.object(sys, "argv", test_args):
      with suppress_output():
        main()

  def test_check_subcommand_file_not_found(self):
    test_args = ["sapphire", "check", "non_existent_file.sp"]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_check_subcommand_syntax_error(self):
    bad_sp = os.path.join(self.temp_dir.name, "bad_syntax_check.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")
    test_args = ["sapphire", "check", bad_sp]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_check_subcommand_semantic_error(self):
    bad_sem = os.path.join(self.temp_dir.name, "bad_sem_check.sp")
    with open(bad_sem, "w", encoding="utf-8") as f:
      f.write("let x: int = \"hello\";\n")
    test_args = ["sapphire", "check", bad_sem]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_check_subcommand_imported_semantic_error(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    dep_sp = os.path.join(self.temp_dir.name, "dep_sem_err.sp")
    with open(dep_sp, "w", encoding="utf-8") as f:
      f.write("export { state }\nvar state: int = 0;\n")
    entry_sp = os.path.join(self.temp_dir.name, "entry_sem_err.sp")
    with open(entry_sp, "w", encoding="utf-8") as f:
      f.write("import dep_sem_err;\nfunc main() {}\n")

    test_args = ["sapphire", "check", entry_sp]
    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", test_args):
      with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buf):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)
    self.assertIn("dep_sem_err.sp", stderr_buf.getvalue())

  def test_check_subcommand_imported_syntax_error(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    dep_sp = os.path.join(self.temp_dir.name, "dep_syn_err.sp")
    with open(dep_sp, "w", encoding="utf-8") as f:
      f.write("func broken( {\n")
    entry_sp = os.path.join(self.temp_dir.name, "entry_syn_err.sp")
    with open(entry_sp, "w", encoding="utf-8") as f:
      f.write("import dep_syn_err;\nfunc main() {}\n")

    test_args = ["sapphire", "check", entry_sp]
    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", test_args):
      with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buf):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)
    self.assertIn("Syntax Error [E_SYNTAX]:", stderr_buf.getvalue())
    self.assertIn("dep_syn_err.sp", stderr_buf.getvalue())

  def test_build_subcommand_compiler_error(self):
    bad_sp = os.path.join(self.temp_dir.name, "bad_build.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")
    test_args = ["sapphire", "build", bad_sp]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_run_subcommand_compiler_error(self):
    bad_sp = os.path.join(self.temp_dir.name, "bad_run.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")
    test_args = ["sapphire", "run", bad_sp]
    with patch.object(sys, "argv", test_args):
      with self.assertRaises(SystemExit) as cm:
        with suppress_output():
          main()
      self.assertEqual(cm.exception.code, 1)

  def test_prepare_exec_env_contains_library_paths(self):
    env = _prepare_exec_env()
    self.assertIn("PYTHONPATH", env)
    self.assertIn("LUA_PATH", env)
    pythonpath = env["PYTHONPATH"]
    self.assertTrue(any("lib" in p for p in pythonpath.split(os.pathsep)))
    luapath = env["LUA_PATH"]
    self.assertTrue("?.lua" in luapath)
    self.assertNotIn(os.path.join("std", "?.lua"), luapath)

  def test_prepare_exec_env_preserves_custom_paths(self):
    custom_py = "/custom/python/path"
    custom_lua = "/custom/lua/path/?.lua"
    with patch.dict(
        os.environ, {"PYTHONPATH": custom_py, "LUA_PATH": custom_lua}
    ):
      env = _prepare_exec_env()
      self.assertIn(custom_py, env["PYTHONPATH"])
      self.assertIn(custom_lua, env["LUA_PATH"])

  def test_run_lua_with_explicit_output_prepends_out_dir_to_luapath(self):
    out_dir = os.path.join(self.temp_dir.name, "lua_out")
    os.makedirs(out_dir, exist_ok=True)
    out_lua = os.path.join(out_dir, "app.lua")
    test_args = ["sapphire", "run", self.sp_file, "-t", "lua", "-o", out_lua]
    captured_env = {}

    def fake_run(cmd, env=None, **kwargs):
      captured_env.update(env or {})
      return subprocess.CompletedProcess(cmd, 0)

    with patch.object(sys, "argv", test_args):
      with patch("subprocess.run", side_effect=fake_run):
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            main()
        self.assertEqual(cm.exception.code, 0)

    real_out = os.path.realpath(out_dir)
    expected_prefix = f"{real_out}/?.lua;{real_out}/?/init.lua;"
    self.assertTrue(captured_env["LUA_PATH"].startswith(expected_prefix))

  def test_check_subcommand_json_success_and_error(self):
    import io
    import json
    from contextlib import redirect_stderr, redirect_stdout
    test_args = ["sapphire", "check", self.sp_file, "--json"]
    stdout_buf = io.StringIO()
    with patch.object(sys, "argv", test_args):
      with redirect_stdout(stdout_buf), redirect_stderr(io.StringIO()):
        main()
    data = json.loads(stdout_buf.getvalue())
    self.assertTrue(data["ok"])
    self.assertEqual(data["errors"], [])
    self.assertIn(self.sp_file, data["files_checked"])

    bad_sem = os.path.join(self.temp_dir.name, "bad_json_check.sp")
    with open(bad_sem, "w", encoding="utf-8") as f:
      f.write('let x: int = "hello";\n')
    test_args_err = ["sapphire", "check", bad_sem, "--json"]
    stdout_err = io.StringIO()
    with patch.object(sys, "argv", test_args_err):
      with redirect_stdout(stdout_err), redirect_stderr(io.StringIO()):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)
    err_data = json.loads(stdout_err.getvalue())
    self.assertFalse(err_data["ok"])
    self.assertEqual(len(err_data["errors"]), 1)
    self.assertEqual(err_data["errors"][0]["severity"], "error")
    self.assertEqual(err_data["errors"][0]["file"], bad_sem)

  def test_check_subcommand_target_lua_no_disk_emit(self):
    import io
    import json
    from contextlib import redirect_stderr, redirect_stdout
    lua_out = os.path.splitext(self.sp_file)[0] + ".lua"
    if os.path.exists(lua_out):
      os.remove(lua_out)
    test_args = ["sapphire", "check", self.sp_file, "-t", "lua", "--json"]
    stdout_buf = io.StringIO()
    with patch.object(sys, "argv", test_args):
      with redirect_stdout(stdout_buf), redirect_stderr(io.StringIO()):
        main()
    data = json.loads(stdout_buf.getvalue())
    self.assertTrue(data["ok"])
    self.assertFalse(os.path.exists(lua_out))

  def test_prepare_exec_env_does_not_shadow_python_stdlib(self):
    env = _prepare_exec_env()
    py_entries = [os.path.abspath(p) for p in env["PYTHONPATH"].split(os.pathsep) if p]
    std_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "../../lib/std")
    )
    self.assertNotIn(std_dir, py_entries)

  def test_check_syntax_error_printed_once_with_syntax_header(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    bad_sp = os.path.join(self.temp_dir.name, "single_syn.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")

    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "check", bad_sp]):
      with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buf):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)

    err_out = stderr_buf.getvalue()
    self.assertEqual(err_out.count("no viable alternative"), 1)
    self.assertIn("Syntax Analysis failed with errors:", err_out)
    self.assertNotIn("Semantic Analysis failed with errors:", err_out)

  def test_duplicate_export_block_handled_in_check_json_and_dump_ast(self):
    import io
    import json
    from contextlib import redirect_stderr, redirect_stdout

    dup_sp = os.path.join(self.temp_dir.name, "dup_export.sp")
    with open(dup_sp, "w", encoding="utf-8") as f:
      f.write("let a = 1;\nexport { a }\nexport { a }\n")

    stdout_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "check", dup_sp, "--json"]):
      with redirect_stdout(stdout_buf), redirect_stderr(io.StringIO()):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)
    payload = json.loads(stdout_buf.getvalue())
    self.assertFalse(payload["ok"])
    self.assertEqual(payload["errors"][0]["code"], "E_SYNTAX")
    self.assertIn("Only a single export block", payload["errors"][0]["message"])

    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "dump-ast", dup_sp]):
      with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buf):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)
    self.assertIn("Only a single export block", stderr_buf.getvalue())

  def test_shortcut_invocation_with_leading_flags_preserves_sys_argv(self):
    orig_argv = ["sapphire", "-t", "lua", self.sp_file]
    argv_copy = list(orig_argv)
    with patch.object(sys, "argv", argv_copy):
      with patch("sapphire.cli.sapphire._find_lua_binary", return_value="/usr/bin/lua"):
        with patch("subprocess.run") as mock_run:
          mock_run.return_value.returncode = 0
          with self.assertRaises(SystemExit) as cm:
            with suppress_output():
              main()
          self.assertEqual(cm.exception.code, 0)
          mock_run.assert_called_once()
      self.assertEqual(sys.argv, orig_argv)

  def test_version_flag(self):
    import io
    from contextlib import redirect_stdout

    for flag in ("--version", "-V"):
      buf = io.StringIO()
      with patch.object(sys, "argv", ["sapphire", flag]):
        with redirect_stdout(buf):
          with self.assertRaises(SystemExit) as cm:
            main()
      self.assertEqual(cm.exception.code, 0)
      self.assertRegex(buf.getvalue().strip(), r"^sapphire \d+\.\d+\.\d+")

  def test_build_default_output_is_concise(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    dep_sp = os.path.join(self.temp_dir.name, "helper.sp")
    with open(dep_sp, "w", encoding="utf-8") as f:
      f.write("export { VAL }\nlet VAL: int = 7;\n")
    entry_sp = os.path.join(self.temp_dir.name, "entry.sp")
    with open(entry_sp, "w", encoding="utf-8") as f:
      f.write("import helper;\nfunc main(): int { return helper.VAL; }\n")
    out_py = os.path.join(self.temp_dir.name, "entry.py")

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "build", entry_sp, "-o", out_py]):
      with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        main()

    self.assertEqual(stdout_buf.getvalue(), f"Built {out_py}\n")
    self.assertEqual(stderr_buf.getvalue(), "")

  def test_build_verbose_flag_prints_detailed_output(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    for flag in ("--verbose", "-v"):
      lua_file = os.path.join(self.temp_dir.name, f"verbose_{flag.lstrip('-')}.lua")
      stdout_buf = io.StringIO()
      stderr_buf = io.StringIO()
      with patch.object(
          sys,
          "argv",
          ["sapphire", "build", self.sp_file, "-t", "lua", "-o", lua_file, flag],
      ):
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
          main()
      out = stdout_buf.getvalue()
      self.assertIn("Reading source file:", out)
      self.assertIn("Parsing program to Parse Tree...", out)
      self.assertIn("Building AST...", out)
      self.assertIn("Running Semantic Analysis & Type Checker...", out)
      self.assertIn("Transpiling to Lua", out)
      self.assertIn("Source map generated at:", out)
      self.assertIn("Compilation successful!", out)
      self.assertEqual(stderr_buf.getvalue(), "")

  def test_build_default_still_emits_warnings_to_stderr(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    warn_sp = os.path.join(self.temp_dir.name, "warn.sp")
    with open(warn_sp, "w", encoding="utf-8") as f:
      f.write(
          "func double_lookup(m: Map<String, int>, k: String): int {\n"
          "  if m.contains(k) {\n"
          "    return m[k];\n"
          "  }\n"
          "  return 0;\n"
          "}\n"
      )
    out_py = os.path.join(self.temp_dir.name, "warn.py")

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "build", warn_sp, "-o", out_py]):
      with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        main()

    self.assertEqual(stdout_buf.getvalue(), f"Built {out_py}\n")
    self.assertIn("Warnings:", stderr_buf.getvalue())

  def test_build_syntax_error_printed_once_to_stderr(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    bad_sp = os.path.join(self.temp_dir.name, "bad_once.sp")
    with open(bad_sp, "w", encoding="utf-8") as f:
      f.write("let x = ;\n")

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "build", bad_sp]):
      with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        with self.assertRaises(SystemExit) as cm:
          main()
      self.assertEqual(cm.exception.code, 1)

    self.assertEqual(stdout_buf.getvalue(), "")
    self.assertEqual(stderr_buf.getvalue().count("no viable alternative"), 1)

  def test_run_default_and_verbose_output(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    # Default `sapphire run` suppresses transpilation noise and execution banner.
    stdout_buf = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "run", self.sp_file]):
      with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        with redirect_stdout(stdout_buf), redirect_stderr(io.StringIO()):
          with self.assertRaises(SystemExit) as cm:
            main()
        self.assertEqual(cm.exception.code, 0)
    self.assertEqual(stdout_buf.getvalue(), "")

    # `sapphire run -v` and shortcut `sapphire -v <file>` restore detailed output.
    for argv in (
        ["sapphire", "run", "-v", self.sp_file],
        ["sapphire", "run", "--verbose", self.sp_file],
        ["sapphire", "-v", self.sp_file],
    ):
      stdout_v = io.StringIO()
      with patch.object(sys, "argv", argv):
        with patch("subprocess.run") as mock_run:
          mock_run.return_value.returncode = 0
          with redirect_stdout(stdout_v), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
              main()
          self.assertEqual(cm.exception.code, 0)
      out = stdout_v.getvalue()
      self.assertIn("Reading source file:", out)
      self.assertIn("Compilation successful!", out)
      self.assertIn("--- Executing Sapphire Program ---", out)

  def test_check_imported_error_deduplicated_text_and_json(self):
    """Verifies imported semantic errors are emitted once in text and --json modes."""
    import io
    import json
    from contextlib import redirect_stderr, redirect_stdout

    with tempfile.TemporaryDirectory() as tmp:
      helper_sp = os.path.join(tmp, "helper.sp")
      main_sp = os.path.join(tmp, "main.sp")
      with open(helper_sp, "w", encoding="utf-8") as f:
        f.write(
            "export { Foo, bad }\n"
            "struct Foo { var x: int = 1; }\n"
            "func bad(f: Foo): Foo { return f; }\n"
        )
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
            "import helper;\n"
            "func main() {\n"
            "  let f = helper.Foo { x = 1 };\n"
            "  let g = helper.bad(f = f);\n"
            "  print(String.from(g.x));\n"
            "}\n"
        )

      # Text mode: error appears exactly once.
      stderr_buf = io.StringIO()
      with patch.object(sys, "argv", ["sapphire", "check", main_sp]):
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buf):
          with self.assertRaises(SystemExit) as cm:
            main()
      self.assertEqual(cm.exception.code, 1)
      self.assertEqual(
          stderr_buf.getvalue().count("Cannot implicitly copy borrowed parameter"),
          1,
      )

      # JSON mode: errors list contains exactly one entry for helper.sp.
      stdout_buf = io.StringIO()
      with patch.object(sys, "argv", ["sapphire", "check", main_sp, "--json"]):
        with redirect_stdout(stdout_buf), redirect_stderr(io.StringIO()):
          with self.assertRaises(SystemExit) as cm:
            main()
      self.assertEqual(cm.exception.code, 1)
      payload = json.loads(stdout_buf.getvalue())
      self.assertEqual(len(payload["errors"]), 1)

  def test_run_ephemeral_temp_dir_vs_love2d_and_explicit_output(self):
    """Verifies `sapphire run` keeps source dirs clean on Python/Lua, but emits in-place for love2d and -o."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    with tempfile.TemporaryDirectory() as tmp:
      helper_sp = os.path.join(tmp, "helper.sp")
      main_sp = os.path.join(tmp, "main.sp")
      with open(helper_sp, "w", encoding="utf-8") as f:
        f.write('export { greet }\nfunc greet(): String { return "hi"; }\n')
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write("import helper;\nfunc main() { print(helper.greet()); }\n")

      # Python default run: leaves no .py or _sapphire_runtime.py in source dir.
      with patch.object(sys, "argv", ["sapphire", "run", main_sp]):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
          with self.assertRaises(SystemExit) as cm:
            main()
      self.assertEqual(cm.exception.code, 0)
      self.assertEqual(sorted(os.listdir(tmp)), ["helper.sp", "main.sp"])

      # Explicit -o writes into the requested path.
      explicit_out = os.path.join(tmp, "explicit.py")
      with patch.object(sys, "argv", ["sapphire", "run", main_sp, "-o", explicit_out]):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
          with self.assertRaises(SystemExit) as cm:
            main()
      self.assertEqual(cm.exception.code, 0)
      self.assertTrue(os.path.exists(explicit_out))

    # Love2D emits `main.lua` into the source directory for asset resolution.
    with tempfile.TemporaryDirectory() as tmp:
      game_sp = os.path.join(tmp, "game.sp")
      main_lua = os.path.join(tmp, "main.lua")
      with open(game_sp, "w", encoding="utf-8") as f:
        f.write("func main() {}\n")
      with patch.object(sys, "argv", ["sapphire", "run", game_sp, "-t", "love2d"]):
        with patch("sapphire.cli.sapphire._find_love_binary", return_value="/usr/bin/love"):
          with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
              with self.assertRaises(SystemExit) as cm:
                main()
      self.assertEqual(cm.exception.code, 0)
      self.assertTrue(os.path.exists(main_lua))
      self.assertFalse(os.path.exists(os.path.join(tmp, "game.lua")))

      # Re-running over a Sapphire-generated main.lua succeeds cleanly.
      with patch.object(sys, "argv", ["sapphire", "run", game_sp, "-t", "love2d"]):
        with patch("sapphire.cli.sapphire._find_love_binary", return_value="/usr/bin/love"):
          with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
              with self.assertRaises(SystemExit) as cm:
                main()
      self.assertEqual(cm.exception.code, 0)

      # Hand-written non-Sapphire main.lua is protected unless -o is passed.
      with open(main_lua, "w", encoding="utf-8") as f:
        f.write("-- custom user main.lua\nfunction love.draw() end\n")
      err_buf = io.StringIO()
      with patch.object(sys, "argv", ["sapphire", "run", game_sp, "-t", "love2d"]):
        with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
          with self.assertRaises(SystemExit) as cm:
            main()
      self.assertEqual(cm.exception.code, 1)
      self.assertIn("Refusing to overwrite existing non-Sapphire", err_buf.getvalue())
      with open(main_lua, encoding="utf-8") as f:
        self.assertIn("custom user main.lua", f.read())

      # Explicit `-o main.lua` overrides the guard.
      with patch.object(
        sys, "argv", ["sapphire", "run", game_sp, "-t", "love2d", "-o", main_lua]
      ):
        with patch("sapphire.cli.sapphire._find_love_binary", return_value="/usr/bin/love"):
          with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
              with self.assertRaises(SystemExit) as cm:
                main()
      self.assertEqual(cm.exception.code, 0)

      from pathlib import Path

      from sapphire.cli.runtime_discovery import is_sapphire_generated_lua

      self.assertFalse(is_sapphire_generated_lua(Path(tmp) / "missing.lua"))

  def test_explain_subcommand(self):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    # 1. Explain a known code (case-insensitive)
    out = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "explain", "e_frozen_lvalue"]):
      with redirect_stdout(out), redirect_stderr(io.StringIO()):
        with self.assertRaises(SystemExit) as cm:
          main()
    self.assertEqual(cm.exception.code, 0)
    self.assertIn("E_FROZEN_LVALUE", out.getvalue())
    self.assertIn("How to fix:", out.getvalue())

    # 2. List all codes via --list
    out_list = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "explain", "--list"]):
      with redirect_stdout(out_list), redirect_stderr(io.StringIO()):
        with self.assertRaises(SystemExit) as cm:
          main()
    self.assertEqual(cm.exception.code, 0)
    self.assertIn("E_USE_AFTER_MOVE", out_list.getvalue())
    self.assertIn("E_ARENA_ESCAPE", out_list.getvalue())

    # 3. Unknown code exits 1 with stderr guidance
    err = io.StringIO()
    with patch.object(sys, "argv", ["sapphire", "explain", "E_NO_SUCH_CODE"]):
      with redirect_stdout(io.StringIO()), redirect_stderr(err):
        with self.assertRaises(SystemExit) as cm:
          main()
    self.assertEqual(cm.exception.code, 1)
    self.assertIn("Unknown diagnostic code", err.getvalue())
    self.assertIn("sapphire explain --list", err.getvalue())

  def test_build_and_run_love2d_with_readonly_lib_dir(self):
    """Verifies CLI `build -t love2d`, `run -t love2d`, and `run -t lua` never write into read-only sapphire/lib/."""
    import shutil

    from sapphire.semantics.module_resolver import find_sapphire_lib_dir

    real_lib = find_sapphire_lib_dir()
    self.assertIsNotNone(real_lib)

    with tempfile.TemporaryDirectory() as root:
      ro_lib = os.path.join(root, "ro_lib")
      shutil.copytree(
          real_lib,
          ro_lib,
          ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
      )
      ro_love2d = os.path.join(ro_lib, "love2d")
      for fname in os.listdir(ro_love2d):
        if fname.endswith((".lua", ".map")) or (
            fname.endswith(".py") and fname != "__init__.py"
        ):
          os.remove(os.path.join(ro_love2d, fname))
      for walk_root, dirs, files in os.walk(ro_lib, topdown=False):
        for fname in files:
          os.chmod(os.path.join(walk_root, fname), 0o444)
        for dname in dirs:
          os.chmod(os.path.join(walk_root, dname), 0o555)
      os.chmod(ro_lib, 0o555)

      try:
        proj_dir = os.path.join(root, "game_proj")
        out_dir = os.path.join(proj_dir, "out")
        os.makedirs(out_dir)
        game_sp = os.path.join(proj_dir, "game.sp")
        with open(game_sp, "w", encoding="utf-8") as f:
          f.write(
              "import lib.love2d.enums;\n"
              "import lib.love2d.love2d;\n"
              "@extern\n"
              "var love: love2d.Love;\n"
              '@export("love.load")\n'
              "func load() {\n"
              "  let _m = enums.DrawMode.Fill;\n"
              "}\n"
          )

        # 1. `sapphire build -t love2d game.sp -o out/main.lua`
        out_main = os.path.join(out_dir, "main.lua")
        with patch(
            "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
            return_value=ro_lib,
        ):
          with patch.object(
              sys, "argv", ["sapphire", "build", "-t", "love2d", game_sp, "-o", out_main]
          ):
            with suppress_output():
              main()

        self.assertTrue(os.path.isfile(out_main))
        self.assertTrue(
            os.path.isfile(os.path.join(out_dir, "lib", "love2d", "love2d.lua"))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(out_dir, "lib", "love2d", "enums.lua"))
        )
        self.assertEqual(
            [f for f in os.listdir(ro_love2d) if f.endswith((".lua", ".map"))],
            [],
        )

        # 2. `sapphire run -t love2d game.sp -o out/main.lua` prepends out_dir to LUA_PATH
        captured_env: dict[str, str] = {}

        def fake_love_run(cmd, env=None, **kwargs):
          captured_env.update(env or {})
          return subprocess.CompletedProcess(cmd, 0)

        with patch(
            "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
            return_value=ro_lib,
        ):
          with patch(
              "sapphire.cli.sapphire._find_love_binary", return_value="/usr/bin/love"
          ):
            with patch("subprocess.run", side_effect=fake_love_run):
              with patch.object(
                  sys,
                  "argv",
                  ["sapphire", "run", "-t", "love2d", game_sp, "-o", out_main],
              ):
                with self.assertRaises(SystemExit) as cm:
                  with suppress_output():
                    main()
        self.assertEqual(cm.exception.code, 0)
        real_out = os.path.realpath(out_dir)
        expected_prefix = f"{real_out}/?.lua;{real_out}/?/init.lua;"
        self.assertTrue(captured_env["LUA_PATH"].startswith(expected_prefix))

        # 3. `sapphire run -t lua game.sp` runs via temp dir and leaves ro_lib & proj_dir clean
        with patch(
            "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
            return_value=ro_lib,
        ):
          with patch(
              "sapphire.cli.sapphire._find_lua_binary", return_value="/usr/bin/lua"
          ):
            with patch("subprocess.run") as mock_lua_run:
              mock_lua_run.return_value.returncode = 0
              with patch.object(
                  sys, "argv", ["sapphire", "run", "-t", "lua", game_sp]
              ):
                with self.assertRaises(SystemExit) as cm:
                  with suppress_output():
                    main()
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(
            [f for f in os.listdir(ro_love2d) if f.endswith((".lua", ".map"))],
            [],
        )
        self.assertFalse(os.path.exists(os.path.join(proj_dir, "lib")))
      finally:
        for walk_root, dirs, files in os.walk(ro_lib):
          os.chmod(walk_root, 0o755)
          for dname in dirs:
            os.chmod(os.path.join(walk_root, dname), 0o755)
          for fname in files:
            os.chmod(os.path.join(walk_root, fname), 0o644)

  def test_collect_sp_watch_files_prunes_ignored_dirs(self):
    """Verifies --dev watcher skips .git, .venv, node_modules, build, dist."""
    from sapphire.cli.sapphire import _collect_sp_watch_files

    with tempfile.TemporaryDirectory() as tmp_dir:
      good = os.path.join(tmp_dir, "app.sp")
      with open(good, "w", encoding="utf-8") as fh:
        fh.write("func main() {}\n")
      for ignored in (".git", ".venv", "node_modules", "build", "dist"):
        bad = os.path.join(tmp_dir, ignored, "skip.sp")
        os.makedirs(os.path.dirname(bad), exist_ok=True)
        with open(bad, "w", encoding="utf-8") as fh:
          fh.write("func main() {}\n")
      from pathlib import Path

      with patch("pathlib.Path.cwd", return_value=Path(tmp_dir)):
        watched = _collect_sp_watch_files(good)
      self.assertIn(os.path.abspath(good), watched)
      for ignored in (".git", ".venv", "node_modules", "build", "dist"):
        self.assertNotIn(
          os.path.abspath(os.path.join(tmp_dir, ignored, "skip.sp")),
          watched,
        )

  def test_find_lua_binary_preference_and_fallbacks(self):
    """Verifies luajit > lua5.1 > lua preference and lua5.1 fallback paths."""
    from sapphire.cli.sapphire import _find_lua_binary

    with patch(
      "shutil.which",
      side_effect=lambda name: {
        "lua": "/usr/bin/lua",
        "lua5.1": "/usr/bin/lua5.1",
        "luajit": "/usr/bin/luajit",
      }.get(name),
    ):
      self.assertEqual(_find_lua_binary(), "/usr/bin/luajit")

    with patch(
      "shutil.which",
      side_effect=lambda name: {
        "lua": "/usr/bin/lua",
        "lua5.1": "/usr/bin/lua5.1",
      }.get(name),
    ):
      self.assertEqual(_find_lua_binary(), "/usr/bin/lua5.1")

    with (
      patch("shutil.which", return_value=None),
      patch(
        "pathlib.Path.is_file",
        autospec=True,
        side_effect=lambda p: str(p) in ("/usr/bin/lua5.1", "/usr/bin/lua"),
      ),
      patch("os.access", return_value=True),
    ):
      self.assertEqual(_find_lua_binary(), "/usr/bin/lua5.1")

  def test_no_sourcemap_hyphen_flag_and_dev_exec_env(self):
    """Verifies --no-sourcemap alias and --dev exec_env propagation (CLI-2)."""
    from sapphire.cli.sapphire import _run_dev_watcher

    with tempfile.TemporaryDirectory() as tmp_dir:
      sp = os.path.join(tmp_dir, "demo.sp")
      out = os.path.join(tmp_dir, "demo.lua")
      with open(sp, "w", encoding="utf-8") as fh:
        fh.write("func main() {}\n")
      with patch.object(
        sys,
        "argv",
        ["sapphire", "build", sp, "-t", "lua", "-o", out, "--no-sourcemap"],
      ):
        with suppress_output():
          main()
      self.assertTrue(os.path.isfile(out))
      self.assertFalse(os.path.exists(out + ".map"))

      custom_env = {"LUA_PATH": "/custom/out/?.lua;;"}
      with (
        patch("subprocess.Popen") as mock_popen,
        patch("time.sleep", side_effect=KeyboardInterrupt),
      ):
        mock_popen.return_value.poll.return_value = None
        with self.assertRaises(SystemExit) as cm:
          with suppress_output():
            _run_dev_watcher(
              sp, out, "lua", False, ["lua", out], exec_env=custom_env
            )
        self.assertEqual(cm.exception.code, 0)
        mock_popen.assert_called_once_with(["lua", out], env=custom_env)

  def test_phase4_cli_build_check_explain_parse_run_and_test_flags(self):
    """Covers build runtime flags, check --no-transitive/--json, explain, parse, run, test."""
    import io
    import json
    import shutil
    from contextlib import redirect_stderr, redirect_stdout

    with tempfile.TemporaryDirectory() as tmp:
      good_sp = os.path.join(tmp, "good.sp")
      with open(good_sp, "w", encoding="utf-8") as fh:
        fh.write('func main() { print("hello_lua_cli"); }\n')
      rt_lua = os.path.join(tmp, "_sapphire_runtime.lua")
      out_lua = os.path.join(tmp, "good.lua")

      # 1. build --emit-runtime-only & --runtime-module & missing source
      with patch.object(
        sys, "argv", ["sapphire", "build", "--emit-runtime-only", rt_lua, "-t", "lua"]
      ):
        with suppress_output():
          main()
      self.assertTrue(os.path.isfile(rt_lua))

      with patch.object(
        sys,
        "argv",
        ["sapphire", "build", good_sp, "-t", "lua", "-o", out_lua, "--runtime-module"],
      ):
        with suppress_output():
          main()
      self.assertTrue(os.path.isfile(out_lua))

      with patch.object(
        sys, "argv", ["sapphire", "build", os.path.join(tmp, "missing.sp")]
      ):
        with self.assertRaises(SystemExit) as cm_miss:
          with suppress_output():
            main()
        self.assertNotEqual(cm_miss.exception.code, 0)

      # 2. check --no-transitive, missing --json, warnings --json, cyclic imports, syntax+sem
      dep_sp = os.path.join(tmp, "dep_bad.sp")
      app_sp = os.path.join(tmp, "app_imp.sp")
      with open(dep_sp, "w", encoding="utf-8") as fh:
        fh.write("export { f }\nfunc f(): int { return 1; }\n")
      with open(app_sp, "w", encoding="utf-8") as fh:
        fh.write("import dep_bad;\nfunc main(): int { return dep_bad.f(); }\n")
      with patch.object(
        sys, "argv", ["sapphire", "check", app_sp, "--no-transitive"]
      ):
        with suppress_output():
          main()

      buf_miss = io.StringIO()
      with (
        patch.object(
          sys,
          "argv",
          ["sapphire", "check", os.path.join(tmp, "nope.sp"), "--json"],
        ),
        redirect_stdout(buf_miss),
        redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as cm_chk,
      ):
        main()
      self.assertEqual(cm_chk.exception.code, 1)
      miss_payload = json.loads(buf_miss.getvalue())
      self.assertFalse(miss_payload["ok"])

      warn_sp = os.path.join(tmp, "warn.sp")
      with open(warn_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "func dl(m: [String: int], k: String): int {\n"
          "  if m.contains(k) { return m[k]; }\n"
          "  return 0;\n"
          "}\n"
        )
      buf_warn = io.StringIO()
      with (
        patch.object(sys, "argv", ["sapphire", "check", warn_sp, "--json"]),
        redirect_stdout(buf_warn),
        redirect_stderr(io.StringIO()),
      ):
        main()
      warn_payload = json.loads(buf_warn.getvalue())
      self.assertTrue(warn_payload["ok"])
      self.assertTrue(
        any(d["severity"] == "warning" for d in warn_payload["warnings"])
      )

      cyc_a = os.path.join(tmp, "cyc_a.sp")
      cyc_b = os.path.join(tmp, "cyc_b.sp")
      with open(cyc_a, "w", encoding="utf-8") as fh:
        fh.write("import cyc_b;\nexport { fa }\nfunc fa(): int { return 1; }\n")
      with open(cyc_b, "w", encoding="utf-8") as fh:
        fh.write("import cyc_a;\nexport { fb }\nfunc fb(): int { return 2; }\n")
      buf_cyc = io.StringIO()
      with (
        patch.object(sys, "argv", ["sapphire", "check", cyc_a, "--json"]),
        redirect_stdout(buf_cyc),
        redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as cm_cyc,
      ):
        main()
      self.assertEqual(cm_cyc.exception.code, 1)
      self.assertTrue(len(json.loads(buf_cyc.getvalue())["errors"]) > 0)

      # 3. explain bare invocation (lists all error codes)
      buf_exp = io.StringIO()
      with (
        patch.object(sys, "argv", ["sapphire", "explain"]),
        redirect_stdout(buf_exp),
        self.assertRaises(SystemExit) as cm_exp,
      ):
        main()
      self.assertEqual(cm_exp.exception.code, 0)
      self.assertIn("E_TYPE_MISMATCH", buf_exp.getvalue())

      # 4. parse & dump-ast
      buf_ast = io.StringIO()
      with (
        patch.object(sys, "argv", ["sapphire", "dump-ast", good_sp]),
        redirect_stdout(buf_ast),
      ):
        main()
      self.assertIn("ProgramNode", buf_ast.getvalue())

      # 5. run -t love2d -v (mocked love binary), --no-sourcemap, and real run -t lua
      with (
        patch("shutil.which", return_value="/usr/bin/love"),
        patch("subprocess.run") as mock_love_run,
        patch.object(
          sys, "argv", ["sapphire", "run", good_sp, "-t", "love2d", "-v", "--no-sourcemap"]
        ),
        self.assertRaises(SystemExit) as cm_love,
      ):
        mock_love_run.return_value.returncode = 0
        with suppress_output():
          main()
      self.assertEqual(cm_love.exception.code, 0)
      self.assertTrue(mock_love_run.called)

      lua_bin = shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
      if lua_bin:
        import subprocess

        proc_lua = subprocess.run(
          [sys.executable, "-m", "sapphire.cli.sapphire", "run", good_sp, "-t", "lua"],
          capture_output=True,
          text=True,
          timeout=15,
        )
        self.assertEqual(proc_lua.returncode, 0, proc_lua.stderr)
        self.assertIn("hello_lua_cli", proc_lua.stdout)

      # 6. sapphire test flag forwarding (--filter, --json, -j)
      with patch("sapphire.cli.test_runner.run_tests", return_value=0) as mock_rt:
        with patch.object(
          sys,
          "argv",
          ["sapphire", "test", good_sp, "--filter", "foo", "--json", "-j", "2"],
        ):
          with self.assertRaises(SystemExit) as cm_t:
            main()
          self.assertEqual(cm_t.exception.code, 0)
        _, kwargs = mock_rt.call_args
        self.assertEqual(kwargs.get("filter_pattern"), "foo")
        self.assertTrue(kwargs.get("json_output"))
        self.assertEqual(kwargs.get("jobs"), 2)

  def test_check_and_json_report_unused_import_and_variable_warnings(self):
    import json
    from contextlib import redirect_stderr

    unused_sp = os.path.join(self.temp_dir.name, "unused_warn.sp")
    with open(unused_sp, "w", encoding="utf-8") as f:
      f.write(
        "import std.math;\n"
        "func main() {\n"
        "  let unused_x = 1;\n"
        "}\n"
      )

    # 1. Human-readable `sapphire check`
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with (
      patch.object(sys, "argv", ["sapphire", "check", unused_sp]),
      redirect_stdout(out_buf),
      redirect_stderr(err_buf),
    ):
      main()
    self.assertIn("W_UNUSED_IMPORT", err_buf.getvalue())
    self.assertIn("W_UNUSED_VARIABLE", err_buf.getvalue())

    # 2. Structured `sapphire check --json`
    json_buf = io.StringIO()
    with (
      patch.object(sys, "argv", ["sapphire", "check", unused_sp, "--json"]),
      redirect_stdout(json_buf),
    ):
      main()
    payload = json.loads(json_buf.getvalue())
    self.assertTrue(payload["ok"])
    self.assertEqual(len(payload["warnings"]), 2)
    self.assertEqual(payload["warnings"][0]["code"], "W_UNUSED_IMPORT")
    self.assertEqual(payload["warnings"][0]["tags"], ["unnecessary"])
    self.assertEqual(payload["warnings"][1]["code"], "W_UNUSED_VARIABLE")
    self.assertEqual(payload["warnings"][1]["tags"], ["unnecessary"])

    # 3. `--deny-warnings` fails in both text and JSON modes when warnings exist
    deny_json = io.StringIO()
    with (
      patch.object(
        sys, "argv", ["sapphire", "check", unused_sp, "--json", "--deny-warnings"]
      ),
      redirect_stdout(deny_json),
      self.assertRaises(SystemExit) as cm_json,
    ):
      main()
    self.assertEqual(cm_json.exception.code, 1)
    deny_payload = json.loads(deny_json.getvalue())
    self.assertFalse(deny_payload["ok"])
    self.assertEqual(len(deny_payload["warnings"]), 2)

    deny_err = io.StringIO()
    with (
      patch.object(
        sys, "argv", ["sapphire", "check", unused_sp, "--deny-warnings"]
      ),
      redirect_stdout(io.StringIO()),
      redirect_stderr(deny_err),
      self.assertRaises(SystemExit) as cm_txt,
    ):
      main()
    self.assertEqual(cm_txt.exception.code, 1)
    self.assertIn("--deny-warnings", deny_err.getvalue())

    # 4. `sapphire explain` resolves WarningCode entries and lists them
    exp_out = io.StringIO()
    with (
      patch.object(sys, "argv", ["sapphire", "explain", "W_DOUBLE_MAP_LOOKUP"]),
      redirect_stdout(exp_out),
      self.assertRaises(SystemExit) as cm_exp,
    ):
      main()
    self.assertEqual(cm_exp.exception.code, 0)
    self.assertIn("W_DOUBLE_MAP_LOOKUP", exp_out.getvalue())

    list_out = io.StringIO()
    with (
      patch.object(sys, "argv", ["sapphire", "explain", "--list"]),
      redirect_stdout(list_out),
      self.assertRaises(SystemExit) as cm_list,
    ):
      main()
    self.assertEqual(cm_list.exception.code, 0)
    self.assertIn("W_UNCONDITIONAL_RECURSION", list_out.getvalue())

  def test_frozen_standalone_python_discovery_and_runtime_asset_fallback(self):
    """Verifies frozen CLI discovers system Python and _MEIPASS runtime assets."""
    import io
    from contextlib import redirect_stderr, redirect_stdout
    from pathlib import Path

    from sapphire.cli.runtime_discovery import find_python_binary
    from sapphire.cli.test_runner import run_tests_python
    from sapphire.code_gen.runtime import _resolve_runtime_asset_path

    # 1. Non-frozen returns sys.executable; frozen uses PATH python3/python.
    self.assertEqual(find_python_binary(), sys.executable)
    with (
      patch.object(sys, "frozen", True, create=True),
      patch("shutil.which", side_effect=lambda n: "/usr/bin/python3" if n == "python3" else None),
    ):
      self.assertEqual(find_python_binary(), "/usr/bin/python3")

    # 2. Frozen `run` without system Python exits 1 with clear guidance.
    err_buf = io.StringIO()
    with (
      patch.object(sys, "argv", ["sapphire", "run", self.sp_file]),
      patch.object(sys, "frozen", True, create=True),
      patch("shutil.which", return_value=None),
      redirect_stdout(io.StringIO()),
      redirect_stderr(err_buf),
      self.assertRaises(SystemExit) as cm_py,
    ):
      main()
    self.assertEqual(cm_py.exception.code, 1)
    self.assertIn("Python interpreter", err_buf.getvalue())

    # 3. Frozen `test_runner` without system Python fails gracefully.
    with tempfile.TemporaryDirectory() as tmp:
      t_sp = os.path.join(tmp, "sample_test.sp")
      with open(t_sp, "w", encoding="utf-8") as fh:
        fh.write("@test\nfunc test_ok() {}\n")
      err_t = io.StringIO()
      with (
        patch.object(sys, "frozen", True, create=True),
        patch("shutil.which", return_value=None),
        redirect_stdout(io.StringIO()),
        redirect_stderr(err_t),
      ):
        passed, failed, logs = run_tests_python(t_sp, ["test_ok"], {})
      self.assertEqual((passed, failed), (0, 1))
      self.assertTrue(any("Python interpreter" in m for m in logs))
      self.assertIn("Python interpreter", err_t.getvalue())

    # 4. Frozen runtime asset path falls back to sys._MEIPASS when needed.
    with tempfile.TemporaryDirectory() as tmp:
      rt_dir = Path(tmp) / "sapphire" / "code_gen" / "runtime"
      rt_dir.mkdir(parents=True)
      custom_asset = rt_dir / "custom_frozen_asset.lua"
      custom_asset.write_text("-- frozen", encoding="utf-8")
      with patch.object(sys, "_MEIPASS", tmp, create=True):
        self.assertEqual(
          _resolve_runtime_asset_path("custom_frozen_asset.lua"), custom_asset
        )
        # Missing asset returns direct path so caller raises FileNotFoundError.
        self.assertTrue(
          str(_resolve_runtime_asset_path("definitely_missing.lua")).endswith(
            "definitely_missing.lua"
          )
        )


if __name__ == "__main__":
  unittest.main()
