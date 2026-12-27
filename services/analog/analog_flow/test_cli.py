from analog_flow import cli


def test_missing_ngspice_exits_2_without_running_corners(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli.shutil, "which", lambda _: None)
    spec = "tools/analog/ldo_surrogate.yaml"
    assert cli.main(["--spec", spec, "--work-root", str(tmp_path)]) == 2
    assert "ngspice not found" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
