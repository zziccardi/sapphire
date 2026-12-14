struct WinCfg {
  var title: String = "";
  var width: int = 0;
}

struct AppCfg {
  var window: WinCfg = WinCfg {};
  var console: bool = false;
}

@export
func configure_app(var t: AppCfg) {
  t.window.title = "FS2";
  t.window.width = 480;
  t.console = true;
}

@export
func append_scores(var items: [int]) {
  items.push(10);
  items.push(20);
}

@test
func test_export_var_struct_and_array_in_place(): int {
  var cfg = AppCfg {};
  configure_app(cfg);
  var scores: [int] = [5];
  append_scores(scores);
  if cfg.window.title == "FS2" && cfg.console {
    return cfg.window.width + scores[0] + scores[1] + scores[2];
  }
  return -1;
}
