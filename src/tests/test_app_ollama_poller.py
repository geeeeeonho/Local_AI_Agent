import launcher.services.ollama as ollama_module
from launcher.app import Application


def test_ollama_poller_reports_only_managed_tracked_service(monkeypatch, tmp_path):
    calls = []

    class _Service:
        def __init__(self, env):
            calls.append(("init", env))

        @staticmethod
        def is_running():
            calls.append(("raw", None))
            return True

        def is_managed_running(self):
            calls.append(("managed", None))
            return False

    monkeypatch.setattr(ollama_module, "OllamaService", _Service)

    poller = Application(tmp_path, object())._build_pollers()["ollama_check"]

    assert poller() is False
    assert calls == [("init", tmp_path), ("managed", None)]


def test_search_poller_does_not_ask_docker_about_a_container_while_the_daemon_is_down(
        monkeypatch, tmp_path):
    from launcher.services.docker import DockerService
    asked = []
    alive = {"value": False}
    monkeypatch.setattr(DockerService, "daemon_alive", staticmethod(lambda: alive["value"]))
    monkeypatch.setattr(DockerService, "container_running",
                        staticmethod(lambda name: asked.append(name) or True))

    pollers = Application(tmp_path, object())._build_pollers()
    assert pollers["docker_check"]() is False
    assert pollers["searxng_check"]() is False
    assert asked == [], "a container cannot run without its daemon"

    alive["value"] = True
    assert pollers["docker_check"]() is True
    assert pollers["searxng_check"]() is True
    assert len(asked) == 1
