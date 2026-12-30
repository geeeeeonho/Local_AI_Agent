from launcher.agent.backend import AgentConfig, ProcessRuntimeSpec
from launcher.agent.native_backend import NativeSandboxOpenInterpreterBackend


def test_native_sandbox_uses_restricted_permission_profile_not_full_access(tmp_path):
    backend = NativeSandboxOpenInterpreterBackend(client_factory=lambda *args: None)
    config = AgentConfig(
        workspace=tmp_path,
        mode="sandbox",
        model="qwen3:8b",
        network_mode="warp",
        profile_name="coding",
        runtime_spec=ProcessRuntimeSpec(command=("docker", "run")),
        instructions="coding profile",
    )

    params = backend._thread_params(config)

    assert "sandbox" not in params
    assert params["config"]["default_permissions"] == "local-ai-sandbox"
    assert params["approvalPolicy"] == "on-request"
    assert params["approvalsReviewer"] == "user"
    assert backend._thread_sandbox_mode(config) == "local-ai-sandbox"
