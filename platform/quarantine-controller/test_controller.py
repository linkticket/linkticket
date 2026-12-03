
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
	resource_version="test-resource-version",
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

    with pytest.raises(RuntimeError, match="Pod UID is missing"):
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
    networking_api = Mock()

    core_api.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            quarantined_pod,
            normal_pod,
            deleting_pod,
        ]
    )

    with patch.object(controller, "process_quarantine_candidate") as process:
        inspect_quarantined_pods(core_api, networking_api)

    core_api.list_namespaced_pod.assert_called_once_with(
        namespace=TARGET_NAMESPACE,
    )

    process.assert_called_once_with(core_api, networking_api, quarantined_pod)

# Evidence collection and S3 upload tests

import controller
from unittest.mock import patch

def test_collect_container_logs():
    pod = make_pod()
    pod.status = SimpleNamespace(
        container_statuses=[
            SimpleNamespace(name="app", restart_count=1)
        ],
        init_container_statuses=[
            SimpleNamespace(name="init", restart_count=0)
        ],
    )
    pod.spec = SimpleNamespace(
        containers=[SimpleNamespace(name="app")],
        init_containers=[SimpleNamespace(name="init")],
    )

    core_api = Mock()
    core_api.read_namespaced_pod_log.side_effect = [
        "app-current-log",
        "init-current-log",
        "app-previous-log",
    ]

    result = controller.collect_container_logs(core_api, pod)

    assert result["app"]["current"] == "app-current-log"
    assert result["app"]["previous"] == "app-previous-log"
    assert result["init"]["current"] == "init-current-log"
    assert core_api.read_namespaced_pod_log.call_count == 3


def test_collect_evidence_includes_related_resources():
    pod = make_pod()
    pod.status = SimpleNamespace(
        container_statuses=[],
        init_container_statuses=[],
    )
    pod.spec = SimpleNamespace(
        containers=[],
        init_containers=[],
    )

    related_event = SimpleNamespace(
        involved_object=SimpleNamespace(uid="test-pod-uid")
    )
    unrelated_event = SimpleNamespace(
        involved_object=SimpleNamespace(uid="another-pod-uid")
    )
    service = SimpleNamespace(name="test-service")
    network_policy = SimpleNamespace(name="test-policy")

    core_api = Mock()
    core_api.list_namespaced_event.return_value.items = [
        related_event,
        unrelated_event,
    ]
    core_api.list_namespaced_service.return_value.items = [service]

    networking_api = Mock()
    networking_api.list_namespaced_network_policy.return_value.items = [
        network_policy
    ]

    with patch.object(controller.client, "ApiClient") as api_client:
        api_client.return_value.sanitize_for_serialization.side_effect = (
            lambda obj: {"serialized": True}
        )

        evidence = controller.collect_evidence(
            core_api,
            networking_api,
            pod,
        )

    assert evidence["schema_version"] == "1.0"
    assert evidence["incident"]["pod_uid"] == "test-pod-uid"
    assert len(evidence["related_events"]) == 1
    assert len(evidence["services"]) == 1
    assert len(evidence["network_policies"]) == 1
    assert "container_logs" in evidence
    assert "pod" in evidence


def test_upload_evidence_uses_expected_s3_location():
    evidence = {"schema_version": "1.0"}

    s3_client = Mock()

    with patch.object(controller, "EVIDENCE_S3_BUCKET", "test-evidence-bucket"), \
         patch.object(controller, "EVIDENCE_S3_PREFIX", "quarantine"), \
         patch.object(controller, "AWS_REGION", "ap-northeast-2"), \
         patch.object(controller.boto3, "client", return_value=s3_client):

        controller.upload_evidence(
            evidence,
            "linkticket",
            "test-pod",
            "test-pod-uid",
        )

    s3_client.put_object.assert_called_once()

    uploaded = s3_client.put_object.call_args.kwargs

    assert uploaded["Bucket"] == "test-evidence-bucket"
    assert uploaded["Key"] == (
        "quarantine/linkticket/test-pod/test-pod-uid/evidence.json"
    )
    assert uploaded["ContentType"] == "application/json"
    assert uploaded["ServerSideEncryption"] == "AES256"


def test_upload_failure_prevents_quarantine():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    core_api = Mock()
    networking_api = Mock()

    with patch.object(
        controller,
        "collect_evidence",
        return_value={"schema_version": "1.0"},
    ), patch.object(
        controller,
        "upload_evidence",
        side_effect=RuntimeError("S3 upload failed"),
    ), patch.object(controller, "quarantine_pod") as quarantine:

        with pytest.raises(RuntimeError, match="S3 upload failed"):
            controller.process_quarantine_candidate(
                core_api,
                networking_api,
                pod,
            )

    quarantine.assert_not_called()


def test_existing_evidence_skips_collection_and_upload():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        annotations={
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
        },
    )

    core_api = Mock()
    networking_api = Mock()

    with patch.object(
        controller,
        "collect_evidence",
    ) as collect, patch.object(
        controller,
        "upload_evidence",
    ) as upload, patch.object(
        controller,
        "quarantine_pod",
    ) as quarantine:

        controller.process_quarantine_candidate(
            core_api,
            networking_api,
            pod,
        )

    collect.assert_not_called()
    upload.assert_not_called()
    quarantine.assert_not_called()

    core_api.delete_namespaced_pod.assert_called_once()

    delete_call = core_api.delete_namespaced_pod.call_args.kwargs

    assert delete_call["name"] == "test-pod"
    assert delete_call["namespace"] == TARGET_NAMESPACE
    assert delete_call["body"].preconditions.uid == "test-pod-uid"


# Updated tests for evidence-aware controller behavior

def test_missing_pod_uid_is_not_patched():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        uid=None,
    )

    core_api = Mock()

    with pytest.raises(RuntimeError, match="Pod UID is missing"):
        quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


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
    networking_api = Mock()

    core_api.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            quarantined_pod,
            normal_pod,
            deleting_pod,
        ]
    )

    with patch.object(
        controller,
        "process_quarantine_candidate",
    ) as process:

        controller.inspect_quarantined_pods(
            core_api,
            networking_api,
        )

    core_api.list_namespaced_pod.assert_called_once_with(
        namespace=TARGET_NAMESPACE,
    )

    process.assert_called_once_with(
        core_api,
        networking_api,
        quarantined_pod,
    )


def test_restore_pod_places_compromised_pod_on_forensic_hold():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    controller.restore_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]
    metadata = body["metadata"]

    assert "labels" not in metadata
    assert metadata["annotations"][
        controller.FORENSIC_HOLD_ANNOTATION
    ] == "true"
    assert metadata["annotations"][
        controller.RESTORE_REQUEST_ANNOTATION
    ] is None

    # Evidence and original app information are preserved.
    assert controller.EVIDENCE_UID_ANNOTATION not in metadata["annotations"]
    assert ORIGINAL_APP_ANNOTATION not in metadata["annotations"]


def test_restore_pod_preserves_quarantine_when_original_app_was_absent():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: ORIGINAL_APP_ABSENT,
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    controller.restore_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]
    metadata = body["metadata"]

    assert "labels" not in metadata
    assert metadata["annotations"][
        controller.FORENSIC_HOLD_ANNOTATION
    ] == "true"

def test_restore_pod_rejects_uid_mismatch():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "different-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()

    with pytest.raises(RuntimeError, match="UID mismatch"):
        controller.restore_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


def test_restore_request_skips_quarantine_processing():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    networking_api = Mock()
    core_api.list_namespaced_pod.return_value.items = [pod]

    with patch.object(controller, "restore_pod") as restore, \
         patch.object(controller, "process_quarantine_candidate") as process:

        controller.inspect_quarantined_pods(core_api, networking_api)

    restore.assert_called_once_with(core_api, pod)
    process.assert_not_called()


def make_replica_pod(uid, node, rs_uid, labels=None, deleting=False):
    pod = make_pod(
        labels=labels or {APP_LABEL: "booking"},
        uid=uid,
        deletion_timestamp="2026-12-02" if deleting else None,
    )
    pod.spec = SimpleNamespace(node_name=node)
    pod.metadata.owner_references = [
        SimpleNamespace(
            kind="ReplicaSet",
            name="booking-rs",
            uid=rs_uid,
            controller=True,
        )
    ]
    return pod


def test_find_same_node_replica_pods():
    target = make_replica_pod(
        "target-uid", "node-a", "rs-1",
        labels={
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
        },
    )

    sibling = make_replica_pod("sibling-uid", "node-a", "rs-1")
    other_node = make_replica_pod("other-node", "node-b", "rs-1")
    other_rs = make_replica_pod("other-rs", "node-a", "rs-2")
    quarantined = make_replica_pod(
        "already-quarantined",
        "node-a",
        "rs-1",
        labels={
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
        },
    )
    deleting = make_replica_pod(
        "deleting-pod", "node-a", "rs-1", deleting=True
    )

    core_api = Mock()
    core_api.list_namespaced_pod.return_value.items = [
        target,
        sibling,
        other_node,
        other_rs,
        quarantined,
        deleting,
    ]

    result = controller.find_same_node_replica_pods(
        core_api,
        target,
    )

    assert [pod.metadata.uid for pod in result] == ["sibling-uid"]


def test_eviction_requires_cordoned_node():
    target = make_replica_pod(
        "target-uid",
        "node-a",
        "rs-1",
        labels={
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
        },
    )

    core_api = Mock()
    core_api.read_node.return_value.spec.unschedulable = False

    with pytest.raises(RuntimeError, match="not cordoned"):
        controller.evict_same_node_replica_pods(
            core_api,
            target,
        )

    core_api.create_namespaced_pod_eviction.assert_not_called()


def test_eviction_preserves_target_pod():
    target = make_replica_pod(
        "target-uid",
        "node-a",
        "rs-1",
        labels={
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
        },
    )

    sibling = make_replica_pod("sibling-uid", "node-a", "rs-1")
    sibling.metadata.name = "healthy-sibling"

    core_api = Mock()
    core_api.read_node.return_value.spec.unschedulable = True
    core_api.list_namespaced_pod.return_value.items = [
        target,
        sibling,
    ]

    result = controller.evict_same_node_replica_pods(
        core_api,
        target,
    )

    assert result == ["healthy-sibling"]
    core_api.create_namespaced_pod_eviction.assert_called_once()

    call = core_api.create_namespaced_pod_eviction.call_args
    assert call.kwargs["name"] == "healthy-sibling"
    assert call.kwargs["namespace"] == TARGET_NAMESPACE


def test_eviction_rejects_non_quarantined_target():
    target = make_replica_pod(
        "target-uid",
        "node-a",
        "rs-1",
    )

    core_api = Mock()

    with pytest.raises(RuntimeError, match="not quarantined"):
        controller.evict_same_node_replica_pods(
            core_api,
            target,
        )

    core_api.read_node.assert_not_called()
    core_api.create_namespaced_pod_eviction.assert_not_called()

# ReplicaSet resolution tests for Talon-mutated Pods

def make_quarantined_orphan_pod():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
            "pod-template-hash": "68bb4fb575",
            "app.kubernetes.io/instance": "linkticket",
            "app.kubernetes.io/component": "booking",
        },
        uid="orphan-target-uid",
    )
    pod.spec = SimpleNamespace(
        node_name="node-a",
    )
    pod.metadata.owner_references = []
    return pod


def make_matching_replicaset(uid="booking-rs-uid"):
    template_labels = {
        APP_LABEL: "booking",
        "pod-template-hash": "68bb4fb575",
        "app.kubernetes.io/instance": "linkticket",
        "app.kubernetes.io/component": "booking",
    }

    selector_labels = dict(template_labels)

    return SimpleNamespace(
        metadata=SimpleNamespace(
            name="linkticket-booking-68bb4fb575",
            uid=uid,
        ),
        spec=SimpleNamespace(
            template=SimpleNamespace(
                metadata=SimpleNamespace(labels=template_labels),
            ),
            selector=SimpleNamespace(match_labels=selector_labels),
        ),
    )


def test_resolve_replicaset_for_talon_mutated_pod():
    target = make_quarantined_orphan_pod()
    replica_set = make_matching_replicaset()

    apps_api = Mock()
    apps_api.list_namespaced_replica_set.return_value.items = [
        replica_set,
    ]

    result = controller.resolve_target_replicaset(
        apps_api,
        target,
    )

    assert result.metadata.uid == "booking-rs-uid"
    apps_api.list_namespaced_replica_set.assert_called_once_with(
        namespace=TARGET_NAMESPACE,
    )


def test_quarantine_recovers_original_app_from_replicaset():
    target = make_quarantined_orphan_pod()
    replica_set = make_matching_replicaset()

    apps_api = Mock()
    apps_api.list_namespaced_replica_set.return_value.items = [
        replica_set,
    ]

    core_api = Mock()

    quarantine_pod(
        core_api,
        target,
        apps_api=apps_api,
    )

    call = core_api.patch_namespaced_pod.call_args
    body = call.kwargs["body"]

    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == "booking"


def test_resolve_replicaset_rejects_ambiguous_matches():
    target = make_quarantined_orphan_pod()

    apps_api = Mock()
    apps_api.list_namespaced_replica_set.return_value.items = [
        make_matching_replicaset("booking-rs-1"),
        make_matching_replicaset("booking-rs-2"),
    ]

    with pytest.raises(RuntimeError, match="exactly one"):
        controller.resolve_target_replicaset(
            apps_api,
            target,
        )


def test_find_same_node_siblings_without_target_owner_reference():
    target = make_quarantined_orphan_pod()
    replica_set = make_matching_replicaset()

    sibling = make_replica_pod(
        "healthy-sibling-uid",
        "node-a",
        "booking-rs-uid",
        labels={
            APP_LABEL: "booking",
            "pod-template-hash": "68bb4fb575",
            "app.kubernetes.io/instance": "linkticket",
            "app.kubernetes.io/component": "booking",
        },
    )

    other_node = make_replica_pod(
        "other-node-uid",
        "node-b",
        "booking-rs-uid",
        labels={
            APP_LABEL: "booking",
            "pod-template-hash": "68bb4fb575",
            "app.kubernetes.io/instance": "linkticket",
            "app.kubernetes.io/component": "booking",
        },
    )

    other_rs = make_replica_pod(
        "other-rs-uid",
        "node-a",
        "different-rs-uid",
        labels={
            APP_LABEL: "booking",
            "pod-template-hash": "68bb4fb575",
            "app.kubernetes.io/instance": "linkticket",
            "app.kubernetes.io/component": "booking",
        },
    )

    core_api = Mock()
    core_api.list_namespaced_pod.return_value.items = [
        target,
        sibling,
        other_node,
        other_rs,
    ]

    apps_api = Mock()
    apps_api.list_namespaced_replica_set.return_value.items = [
        replica_set,
    ]

    result = controller.find_same_node_replica_pods(
        core_api,
        target,
        apps_api,
    )

    assert [pod.metadata.uid for pod in result] == [
        "healthy-sibling-uid",
    ]
    assert core_api.list_namespaced_pod.call_args.kwargs[
        "label_selector"
    ]




def test_eviction_uses_resolved_replicaset_and_preserves_target():
    target = make_quarantined_orphan_pod()
    replica_set = make_matching_replicaset()

    sibling = make_replica_pod(
        "healthy-sibling-uid",
        "node-a",
        "booking-rs-uid",
        labels={
            APP_LABEL: "booking",
            "pod-template-hash": "68bb4fb575",
            "app.kubernetes.io/instance": "linkticket",
            "app.kubernetes.io/component": "booking",
        },
    )

    sibling.metadata.name = "healthy-sibling"

    core_api = Mock()
    core_api.read_node.return_value.spec.unschedulable = True
    core_api.list_namespaced_pod.return_value.items = [
        target,
        sibling,
    ]

    apps_api = Mock()
    apps_api.list_namespaced_replica_set.return_value.items = [
        replica_set,
    ]

    result = controller.evict_same_node_replica_pods(
        core_api,
        target,
        apps_api,
    )

    assert result == ["healthy-sibling"]
    core_api.create_namespaced_pod_eviction.assert_called_once()

    eviction_call = core_api.create_namespaced_pod_eviction.call_args
    assert eviction_call.kwargs["name"] == "healthy-sibling"
    assert eviction_call.kwargs["namespace"] == TARGET_NAMESPACE

    # The quarantined target itself must never be evicted.
    assert eviction_call.kwargs["name"] != target.metadata.name


def test_eviction_defers_when_pdb_rejects_request():
    target = make_quarantined_orphan_pod()
    replica_set = make_matching_replicaset()

    sibling = make_replica_pod(
        "healthy-sibling-uid",
        "node-a",
        "booking-rs-uid",
        labels={
            APP_LABEL: "booking",
            "pod-template-hash": "68bb4fb575",
            "app.kubernetes.io/instance": "linkticket",
            "app.kubernetes.io/component": "booking",
        },
    )

    core_api = Mock()
    core_api.read_node.return_value.spec.unschedulable = True
    core_api.list_namespaced_pod.return_value.items = [sibling]
    core_api.create_namespaced_pod_eviction.side_effect = ApiException(
        status=429,
        reason="Too Many Requests",
    )

    apps_api = Mock()
    apps_api.list_namespaced_replica_set.return_value.items = [
        replica_set,
    ]

    result = controller.evict_same_node_replica_pods(
        core_api,
        target,
        apps_api,
    )

    assert result == []
    core_api.create_namespaced_pod_eviction.assert_called_once()

    patch_call = core_api.patch_namespaced_pod.call_args
    annotations = patch_call.kwargs["body"]["metadata"]["annotations"]

    assert annotations[
        controller.EVICTION_RETRY_COUNT_ANNOTATION
    ] == "1"

    assert int(
        annotations[controller.EVICTION_RETRY_AFTER_ANNOTATION]
    ) > int(controller.datetime.now(controller.timezone.utc).timestamp())

def test_forensic_hold_pod_skips_all_quarantine_processing():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "booking",
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
            controller.FORENSIC_HOLD_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    networking_api = Mock()
    core_api.list_namespaced_pod.return_value.items = [pod]

    with patch.object(controller, "restore_pod") as restore, \
         patch.object(controller, "process_quarantine_candidate") as process:

        controller.inspect_quarantined_pods(
            core_api,
            networking_api,
        )

    restore.assert_not_called()
    process.assert_not_called()


# Deletion safety tests

def test_s3_upload_failure_prevents_pod_deletion():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        uid="test-pod-uid",
    )

    core_api = Mock()
    networking_api = Mock()

    with patch.object(
        controller,
        "collect_evidence",
        return_value={"schema_version": "1.0"},
    ), patch.object(
        controller,
        "upload_evidence",
        side_effect=RuntimeError("S3 upload failed"),
    ):
        with pytest.raises(RuntimeError, match="S3 upload failed"):
            controller.process_quarantine_candidate(
                core_api,
                networking_api,
                pod,
            )

    core_api.patch_namespaced_pod.assert_not_called()
    core_api.delete_namespaced_pod.assert_not_called()


def test_evidence_annotation_failure_prevents_pod_deletion():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        uid="test-pod-uid",
    )

    core_api = Mock()
    networking_api = Mock()

    core_api.patch_namespaced_pod.side_effect = ApiException(
        status=403,
        reason="Forbidden",
    )

    with patch.object(
        controller,
        "collect_evidence",
        return_value={"schema_version": "1.0"},
    ), patch.object(
        controller,
        "upload_evidence",
    ) as upload:

        with pytest.raises(ApiException):
            controller.process_quarantine_candidate(
                core_api,
                networking_api,
                pod,
            )

    upload.assert_called_once()
    core_api.patch_namespaced_pod.assert_called_once()
    core_api.delete_namespaced_pod.assert_not_called()


def test_forensic_hold_prevents_evidence_collection_and_deletion():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        annotations={
            controller.FORENSIC_HOLD_ANNOTATION: "true",
        },
        uid="test-pod-uid",
    )

    core_api = Mock()
    networking_api = Mock()

    with patch.object(
        controller,
        "collect_evidence",
    ) as collect, patch.object(
        controller,
        "upload_evidence",
    ) as upload:

        controller.process_quarantine_candidate(
            core_api,
            networking_api,
            pod,
        )

    collect.assert_not_called()
    upload.assert_not_called()
    core_api.patch_namespaced_pod.assert_not_called()
    core_api.delete_namespaced_pod.assert_not_called()


def test_uid_conflict_uses_original_pod_uid_precondition():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        annotations={
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
        },
        uid="test-pod-uid",
    )

    core_api = Mock()
    networking_api = Mock()

    core_api.delete_namespaced_pod.side_effect = ApiException(
        status=409,
        reason="Conflict",
    )

    controller.process_quarantine_candidate(
        core_api,
        networking_api,
        pod,
    )

    core_api.delete_namespaced_pod.assert_called_once()

    delete_options = core_api.delete_namespaced_pod.call_args.kwargs["body"]

    assert delete_options.preconditions.uid == "test-pod-uid"

def test_resource_version_conflict_prevents_pod_deletion():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        uid="test-pod-uid",
    )

    core_api = Mock()
    networking_api = Mock()

    core_api.patch_namespaced_pod.side_effect = ApiException(
        status=409,
        reason="Conflict",
    )

    with patch.object(
        controller,
        "collect_evidence",
        return_value={"schema_version": "1.0"},
    ), patch.object(
        controller,
        "upload_evidence",
    ):
        with pytest.raises(ApiException):
            controller.process_quarantine_candidate(
                core_api,
                networking_api,
                pod,
            )

    patch_body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert (
        patch_body["metadata"]["resourceVersion"]
        == "test-resource-version"
    )
    core_api.delete_namespaced_pod.assert_not_called()