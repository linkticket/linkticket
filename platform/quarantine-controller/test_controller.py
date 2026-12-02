
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kubernetes.client.exceptions import ApiException

from controller import (
    APP_LABEL,
    ORIGINAL_APP_ANNOTATION,
    ORIGINAL_APP_ABSENT,
    QUARANTINE_LABEL,
    QUARANTINE_UID_LABEL,
    QUARANTINED_APP_VALUE,
    TARGET_NAMESPACE,
    inspect_quarantined_pods,
    is_target_pod,
    quarantine_pod,
)


def make_pod(
    labels=None,
    annotations=None,
    deletion_timestamp=None,
    uid="test-pod-uid",
):
    metadata = SimpleNamespace(
        name="test-pod",
        namespace=TARGET_NAMESPACE,
        uid=uid,
        labels=labels or {},
        annotations=annotations or {},
        deletion_timestamp=deletion_timestamp,
    )
    return SimpleNamespace(metadata=metadata)


# Quarantine label tests

def test_quarantine_label():
    pod = make_pod({QUARANTINE_LABEL: "true"})
    assert is_target_pod(pod) is True


def test_missing_label():
    pod = make_pod({})
    assert is_target_pod(pod) is False


def test_false_label():
    pod = make_pod({QUARANTINE_LABEL: "false"})
    assert is_target_pod(pod) is False


def test_deleting_pod():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        deletion_timestamp="2026-11-25",
    )
    assert is_target_pod(pod) is False


# Quarantine processing tests

def test_quarantine_changes_app_and_preserves_original():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    core_api = Mock()

    quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_called_once()

    call = core_api.patch_namespaced_pod.call_args
    body = call.kwargs["body"]

    assert call.kwargs["name"] == "test-pod"
    assert call.kwargs["namespace"] == TARGET_NAMESPACE

    assert body["metadata"]["labels"][APP_LABEL] == (
        QUARANTINED_APP_VALUE
    )

    assert body["metadata"]["labels"][QUARANTINE_UID_LABEL] == (
        "test-pod-uid"
    )

    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == "main"


def test_quarantine_booking_pod():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "booking",
    })

    core_api = Mock()

    quarantine_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] == "quarantined"
    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == "booking"


def test_already_quarantined_pod_is_not_patched_again():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
            QUARANTINE_UID_LABEL: "test-pod-uid",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
        },
    )

    core_api = Mock()

    quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


def test_missing_original_app_is_recorded():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
    })

    core_api = Mock()

    quarantine_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] == "quarantined"
    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == ORIGINAL_APP_ABSENT


def test_missing_pod_uid_is_not_patched():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        uid=None,
    )

    core_api = Mock()

    quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


def test_raise_exception_when_patch_fails():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    core_api = Mock()
    core_api.patch_namespaced_pod.side_effect = ApiException(
        status=403,
        reason="Forbidden",
    )

    with pytest.raises(ApiException):
        quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_called_once()


# Namespace-scoped inspection test

def test_inspect_quarantined_pods():
    quarantined_pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    normal_pod = make_pod({
        APP_LABEL: "booking",
    })

    deleting_pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        deletion_timestamp="2026-11-25",
    )

    core_api = Mock()
    core_api.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            quarantined_pod,
            normal_pod,
            deleting_pod,
        ]
    )

    inspect_quarantined_pods(core_api)

    core_api.list_namespaced_pod.assert_called_once_with(
        namespace=TARGET_NAMESPACE,
    )

    core_api.patch_namespaced_pod.assert_called_once()

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] == "quarantined"
    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == "main"
