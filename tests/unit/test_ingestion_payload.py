import pytest

from vouch.api.ingestion import decode_submission_payload, encode_submission_payload


def test_encode_submission_payload_is_canonical_json() -> None:
    payload = {"message": "pay now", "event_id": "evt-1"}

    encoded = encode_submission_payload(payload)

    assert encoded == '{"event_id":"evt-1","message":"pay now"}'


def test_decode_submission_payload_restores_mapping() -> None:
    encoded = '{"message":"pay now","event_id":"evt-1"}'

    assert decode_submission_payload(encoded) == {
        "message": "pay now",
        "event_id": "evt-1",
    }


def test_decode_submission_payload_rejects_non_mapping() -> None:
    with pytest.raises(ValueError, match="mapping"):
        decode_submission_payload('["not", "a", "payload"]')
