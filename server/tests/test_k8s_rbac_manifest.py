"""The Kubernetes RBAC reference manifest stays read-only and exactly as documented."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "deploy" / "k8s" / "cronrack-agent-rbac.yaml"

EXPECTED_TRIPLES = {
    ("", "namespaces", "get", ("kube-system",)),
    ("", "events", "list", ()),
    ("", "nodes", "list", ()),
    ("", "persistentvolumeclaims", "list", ()),
    ("", "pods", "list", ()),
    ("apps", "daemonsets", "list", ()),
    ("apps", "deployments", "list", ()),
    ("apps", "statefulsets", "list", ()),
    ("argoproj.io", "applications", "list", ()),
    ("helm.cattle.io", "helmcharts", "list", ()),
    ("metrics.k8s.io", "nodes", "list", ()),
}
FORBIDDEN_RESOURCES = {
    "secrets",
    "configmaps",
    "pods/exec",
    "pods/log",
    "pods/attach",
    "pods/portforward",
    "serviceaccounts/token",
    "*",
}


@pytest.fixture(scope="module")
def docs() -> list[dict]:
    return list(yaml.safe_load_all(MANIFEST.read_text(encoding="utf-8")))


def of_kind(docs, kind):
    found = [d for d in docs if d["kind"] == kind]
    assert len(found) == 1
    return found[0]


def triples(role) -> set[tuple]:
    out = set()
    for rule in role["rules"]:
        for group in rule["apiGroups"]:
            for resource in rule["resources"]:
                for verb in rule["verbs"]:
                    out.add((group, resource, verb, tuple(rule.get("resourceNames", ()))))
    return out


def test_only_the_three_expected_objects(docs):
    assert len(docs) == 3
    assert sorted(d["kind"] for d in docs) == [
        "ClusterRole",
        "ClusterRoleBinding",
        "ServiceAccount",
    ]


def test_role_has_no_aggregation_or_non_resource_urls(docs):
    role = of_kind(docs, "ClusterRole")
    assert role["metadata"]["name"] == "cronrack-agent-read"
    assert "aggregationRule" not in role
    assert all("nonResourceURLs" not in rule for rule in role["rules"])


def test_role_grants_exactly_the_documented_reads(docs):
    assert triples(of_kind(docs, "ClusterRole")) == EXPECTED_TRIPLES


def test_role_has_nothing_sensitive_or_wild(docs):
    role = of_kind(docs, "ClusterRole")
    resources = {r for rule in role["rules"] for r in rule["resources"]}
    assert not resources & FORBIDDEN_RESOURCES
    assert not [r for r in resources if "/" in r]
    for rule in role["rules"]:
        for field in ("apiGroups", "resources", "verbs"):
            assert "*" not in rule[field]
        for verb in rule["verbs"]:
            if verb != "list":
                assert verb == "get"
                assert rule["resources"] == ["namespaces"]
                assert rule["resourceNames"] == ["kube-system"]


def test_binding_points_at_the_role_and_one_service_account(docs):
    binding = of_kind(docs, "ClusterRoleBinding")
    assert binding["metadata"]["name"] == "cronrack-agent-read"
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "cronrack-agent-read",
    }
    assert len(binding["subjects"]) == 1
    subject = binding["subjects"][0]
    assert (subject["kind"], subject["name"], subject["namespace"]) == (
        "ServiceAccount",
        "cronrack-agent",
        "monitoring",
    )


def test_service_account_does_not_automount_a_token(docs):
    account = of_kind(docs, "ServiceAccount")
    assert account["metadata"]["name"] == "cronrack-agent"
    assert account["metadata"]["namespace"] == "monitoring"
    assert account["automountServiceAccountToken"] is False


# --- docs --------------------------------------------------------------------------------


def test_kubernetes_doc_points_at_the_manifest():
    text = (ROOT / "docs" / "kubernetes-monitoring.md").read_text(encoding="utf-8")
    assert "no YAML on purpose" not in text
    assert "deploy/k8s/cronrack-agent-rbac.yaml" in text


@pytest.mark.parametrize(
    "phrase",
    ["--kubeconfig=/dev/null", "auth can-i --list", "Container inspect", "is **not** on the list"],
)
def test_trust_doc_text(phrase):
    text = (ROOT / "docs" / "trust-the-agent.md").read_text(encoding="utf-8")
    assert phrase in text
