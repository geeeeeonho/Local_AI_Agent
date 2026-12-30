import pytest

from launcher.privacy_policy import blocked_outbound_reason


@pytest.mark.parametrize(
    "payload",
    [
        '{"api_key": "secret-value-123456"}',
        '{"access_token": "token-value-123456"}',
        '{"authorization": "Bearer abcdefghijklmnop"}',
        '{"cookie": "sessionid=private-value-123"}',
        'password = "a long password value"',
        "api_key=secret-value-123456",
    ],
)
def test_credential_assignments_are_blocked_in_plain_and_json_payloads(payload):
    assert blocked_outbound_reason(payload) == "blocked outbound secret/token"


@pytest.mark.parametrize(
    "payload",
    [
        '{"query": "private@example.test"}',
        '{"query": "010-1234-5678"}',
        '{"query": "public information about local AI"}',
        'cookie = chocolate chip',
        'authorization = constitutional law',
    ],
)
def test_ordinary_personal_identifiers_are_not_blanket_blocked(payload):
    assert blocked_outbound_reason(payload) is None
