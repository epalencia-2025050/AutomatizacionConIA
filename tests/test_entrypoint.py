import main as entrypoint


def test_no_arguments_open_web_dashboard_without_running_pipeline(monkeypatch):
    dashboard_calls = []

    def open_dashboard():
        dashboard_calls.append(True)

    monkeypatch.setattr("src.gui.app.main", open_dashboard)
    monkeypatch.setattr(
        entrypoint, "Orchestrator",
        lambda: (_ for _ in ()).throw(AssertionError("pipeline must not run")))

    assert entrypoint.main([]) == 0
    assert dashboard_calls == [True]
