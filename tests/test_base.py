from epys import paths
from epys.settings import Settings


def test_settings_defaults_and_save(tmp_path):
    f = tmp_path / "s.json"
    s = Settings(f)
    assert s["lang"] == "auto" and s["theme"] == "dark" and s["show_images"] == "never"
    s.save({"theme": "light", "nonsense": 1})
    s2 = Settings(f)
    assert s2["theme"] == "light" and "nonsense" not in s2


def test_data_dir_override(data):
    assert paths.data_dir() == data and data.is_dir()
