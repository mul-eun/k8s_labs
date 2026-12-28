#!/usr/bin/env python3
"""Shows what is done and what is left in README.md. Never changes cluster resources.

It never reads Secret values: it only looks at which Secrets the pods refer to.

Exit codes: 0 all done, 1 work left, 2 could not check.
Environment: LAB_NS, CLUSTER (default: lab03, minikube).

It works in three phases: gather a Snapshot, evaluate it into a Report, render the Report.
To add a check, write a function and list it in SECTIONS.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path, PurePosixPath
from typing import Any

# --- Model: the lab as the checks see it ---


class CheckerError(Exception):
    """The state could not be read, so no verdict is possible."""


class Step(IntEnum):
    """Step numbers in README.md."""

    NAMESPACE = 1
    CONFIG_MAP = 2
    SECRET = 3
    POSTGRES = 4
    STORAGE = 5
    REDIS = 6
    SERVICES = 7
    BACKEND = 8
    MANIFESTS = 9
    NODE = 13
    ISOLATION = 14


type Labels = Mapping[str, str]


@dataclass(frozen=True)
class Requirement:
    key: str
    operator: str
    values: frozenset[str]

    def matches(self, labels: Labels) -> bool:
        match self.operator:
            case "In":
                return labels.get(self.key) in self.values
            case "NotIn":
                return labels.get(self.key) not in self.values
            case "Exists":
                return self.key in labels
            case "DoesNotExist":
                return self.key not in labels
            case _:
                raise CheckerError(f"Unknown selector operator: {self.operator}")


@dataclass(frozen=True)
class Selector:
    requirements: tuple[Requirement, ...]

    def matches(self, labels: Labels) -> bool:
        return all(requirement.matches(labels) for requirement in self.requirements)


@dataclass(frozen=True)
class Workload:
    name: str
    image: str
    labels: Labels
    wanted: int
    ready: int
    config_maps: frozenset[str]
    secrets: frozenset[str]
    plain_env: Mapping[str, str]
    pinned_to_node: bool

    @property
    def is_ready(self) -> bool:
        return self.wanted > 0 and self.ready >= self.wanted

    def runs(self, image: str) -> bool:
        return self.image.rsplit("/", 1)[-1].startswith(image)


@dataclass(frozen=True)
class ClaimMount:
    claim: str
    path: PurePosixPath


@dataclass(frozen=True)
class Service:
    name: str
    selector: Selector | None
    ready_endpoints: int
    endpoint_ports: frozenset[int]

    def targets(self, workload: Workload) -> bool:
        return self.selector is not None and self.selector.matches(workload.labels)


@dataclass(frozen=True)
class IngressPolicy:
    name: str
    selector: Selector
    open_beyond_namespace: bool


@dataclass(frozen=True)
class Manifests:
    count: int
    without_namespace: tuple[str, ...]


@dataclass(frozen=True)
class Cluster:
    namespace: str
    namespace_exists: bool
    stateful_sets: tuple[Workload, ...]
    deployments: tuple[Workload, ...]
    claim_mounts: Mapping[str, tuple[ClaimMount, ...]]
    bound_claims: frozenset[str]
    services: tuple[Service, ...]
    policies: tuple[IngressPolicy, ...]

    @property
    def postgres(self) -> Workload | None:
        return _first_running(self.stateful_sets, "postgres:")

    @property
    def redis(self) -> Workload | None:
        return _first_running(self.deployments, "redis:")

    @property
    def backend(self) -> Workload | None:
        return _first_running(self.deployments, "http-echo")

    @property
    def lab_workloads(self) -> tuple[Workload, ...]:
        found = (self.postgres, self.redis, self.backend)
        return tuple(workload for workload in found if workload is not None)


def _first_running(workloads: Iterable[Workload], image: str) -> Workload | None:
    return next((workload for workload in workloads if workload.runs(image)), None)


def first_pod_name(stateful_set: Workload) -> str:
    return f"{stateful_set.name}-0"


@dataclass(frozen=True)
class Snapshot:
    """Everything the checks need, gathered before any of them runs."""

    cluster: Cluster
    postgres_accepts_connections: bool
    manifests: Manifests


@dataclass(frozen=True)
class Finding:
    done: bool
    message: str
    step: Step


@dataclass(frozen=True)
class Section:
    title: str
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class Report:
    sections: tuple[Section, ...]

    @property
    def done_count(self) -> int:
        return sum(finding.done for finding in self._findings)

    @property
    def left_count(self) -> int:
        return len(self._findings) - self.done_count

    @property
    def _findings(self) -> tuple[Finding, ...]:
        return tuple(finding for section in self.sections for finding in section.findings)


# --- Gather: kubectl JSON and YAML files, translated into the model ---

type Json = dict[str, Any]

PROCESS_TIMEOUT_SECONDS = 20
SERVICE_NAME_LABEL = "kubernetes.io/service-name"
NAMESPACE_NAME_LABEL = "kubernetes.io/metadata.name"


class Kubectl:
    """Bound to one context, so a context switch elsewhere cannot redirect a running check."""

    def __init__(self, context: str, namespace: str) -> None:
        self._target = ["--context", context, "--request-timeout=10s"]
        self._namespace = namespace

    @classmethod
    def for_cluster(cls, expected: str, namespace: str) -> "Kubectl":
        config = _read_json(["config", "view", "--minify"])
        current = config["contexts"][0]
        actual = current["context"]["cluster"]
        if actual != expected:
            raise CheckerError(
                f"Current cluster is '{actual}', expected '{expected}'. "
                "Switch context, or set CLUSTER."
            )
        return cls(current["name"], namespace)

    def read_cluster(self) -> Cluster:
        namespaces = _read_json([*self._target, "get", "namespaces"])["items"]
        return Cluster(
            namespace=self._namespace,
            namespace_exists=any(
                item["metadata"]["name"] == self._namespace for item in namespaces
            ),
            stateful_sets=tuple(_to_workload(item) for item in self._list("statefulsets")),
            deployments=tuple(_to_workload(item) for item in self._list("deployments")),
            claim_mounts={
                item["metadata"]["name"]: _to_claim_mounts(item["spec"])
                for item in self._list("pods")
            },
            bound_claims=frozenset(
                item["metadata"]["name"]
                for item in self._list("persistentvolumeclaims")
                if item["status"].get("phase") == "Bound"
            ),
            services=self._read_services(),
            policies=tuple(
                _to_ingress_policy(item, self._namespace)
                for item in self._list("networkpolicies")
                if "Ingress" in item["spec"].get("policyTypes", ["Ingress"])
            ),
        )

    def postgres_accepts_connections(self, pod: str) -> bool:
        command = ["exec", pod, "-n", self._namespace, "--", "pg_isready", "-q", "-t", "5"]
        return _run([*self._target, *command]).returncode == 0

    def _read_services(self) -> tuple[Service, ...]:
        slices = self._list("endpointslices")
        return tuple(_to_service(item, slices) for item in self._list("services"))

    def _list(self, resource: str) -> list[Json]:
        items: list[Json] = _read_json([*self._target, "get", resource, "-n", self._namespace])[
            "items"
        ]
        return items


def _run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["kubectl", *arguments],
            capture_output=True,
            text=True,
            timeout=PROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as error:
        raise CheckerError("kubectl not found") from error
    except subprocess.TimeoutExpired as error:
        raise CheckerError("kubectl timed out. Is the cluster running?") from error


def _read_json(arguments: list[str]) -> Json:
    result = _run([*arguments, "-o", "json"])
    if result.returncode != 0:
        raise CheckerError(f"kubectl failed: {result.stderr.strip()}")
    parsed: Json = json.loads(result.stdout)
    return parsed


def _to_workload(item: Json) -> Workload:
    template = item["spec"]["template"]
    pod = template["spec"]
    container = pod["containers"][0]
    variables = container.get("env", [])
    return Workload(
        name=item["metadata"]["name"],
        image=container["image"],
        labels=template["metadata"].get("labels", {}),
        wanted=item["spec"]["replicas"],
        ready=item["status"].get("readyReplicas", 0),
        config_maps=_references(pod, container, "configMap", "configMapKeyRef", "configMapRef"),
        secrets=_references(pod, container, "secret", "secretKeyRef", "secretRef"),
        plain_env={entry["name"]: entry["value"] for entry in variables if "value" in entry},
        pinned_to_node=_is_pinned(pod),
    )


def _references(
    pod: Json, container: Json, volume_kind: str, key_ref: str, env_from_ref: str
) -> frozenset[str]:
    """Names of the ConfigMaps or Secrets a container uses through volumes, env or envFrom."""
    mounted = {mount["name"] for mount in container.get("volumeMounts", [])}
    volumes = (
        volume[volume_kind].get("name") or volume[volume_kind].get("secretName")
        for volume in pod.get("volumes", [])
        if volume_kind in volume and volume["name"] in mounted
    )
    variables = (
        entry["valueFrom"][key_ref]["name"]
        for entry in container.get("env", [])
        if key_ref in entry.get("valueFrom", {})
    )
    whole = (
        source[env_from_ref]["name"]
        for source in container.get("envFrom", [])
        if env_from_ref in source
    )
    return frozenset([*volumes, *variables, *whole])


def _is_pinned(pod: Json) -> bool:
    required = (
        pod.get("affinity", {})
        .get("nodeAffinity", {})
        .get("requiredDuringSchedulingIgnoredDuringExecution")
    )
    return bool(pod.get("nodeSelector") or pod.get("nodeName") or required)


def _to_claim_mounts(pod: Json) -> tuple[ClaimMount, ...]:
    claims = {
        volume["name"]: volume["persistentVolumeClaim"]["claimName"]
        for volume in pod.get("volumes", [])
        if "persistentVolumeClaim" in volume
    }
    return tuple(
        ClaimMount(claims[mount["name"]], PurePosixPath(mount["mountPath"]))
        for mount in pod["containers"][0].get("volumeMounts", [])
        if mount["name"] in claims
    )


def _to_service(item: Json, slices: list[Json]) -> Service:
    name = item["metadata"]["name"]
    own = [
        piece
        for piece in slices
        if piece["metadata"].get("labels", {}).get(SERVICE_NAME_LABEL) == name
    ]
    labels = item["spec"].get("selector")
    return Service(
        name=name,
        selector=_to_selector({"matchLabels": labels}) if labels else None,
        ready_endpoints=sum(
            endpoint.get("conditions", {}).get("ready") is True
            for piece in own
            for endpoint in piece.get("endpoints") or []
        ),
        endpoint_ports=frozenset(
            port["port"] for piece in own for port in piece.get("ports") or [] if port.get("port")
        ),
    )


def _to_selector(selector: Json) -> Selector:
    labels = selector.get("matchLabels") or {}
    expressions = selector.get("matchExpressions") or []
    return Selector(
        (
            *(Requirement(key, "In", frozenset({value})) for key, value in labels.items()),
            *(
                Requirement(entry["key"], entry["operator"], frozenset(entry.get("values") or []))
                for entry in expressions
            ),
        )
    )


def _to_ingress_policy(item: Json, namespace: str) -> IngressPolicy:
    rules = item["spec"].get("ingress") or []
    return IngressPolicy(
        name=item["metadata"]["name"],
        selector=_to_selector(item["spec"].get("podSelector") or {}),
        open_beyond_namespace=any(_is_open_beyond(rule, namespace) for rule in rules),
    )


def _is_open_beyond(rule: Json, namespace: str) -> bool:
    """A rule without peers allows everyone. A peer without a namespace means this namespace."""
    peers = rule.get("from") or []
    only_this_namespace = {"matchLabels": {NAMESPACE_NAME_LABEL: namespace}}
    return not peers or any(
        "ipBlock" in peer
        or ("namespaceSelector" in peer and peer["namespaceSelector"] != only_this_namespace)
        for peer in peers
    )


DOCUMENT_SEPARATOR = re.compile(r"^---.*$", re.MULTILINE)
RESOURCE_KIND = re.compile(r"^kind:", re.MULTILINE)
NAMESPACE_KIND = re.compile(r"^kind: Namespace\s*$", re.MULTILINE)
NAMESPACE_FIELD = re.compile(r"^  namespace:", re.MULTILINE)


def read_manifests(project: Path) -> Manifests:
    paths = sorted(project.rglob("*.y*ml"))
    return Manifests(
        count=len(paths),
        without_namespace=tuple(
            str(path.relative_to(project)) for path in paths if _lacks_namespace(path.read_text())
        ),
    )


def _lacks_namespace(manifest: str) -> bool:
    return any(
        RESOURCE_KIND.search(document)
        and not NAMESPACE_KIND.search(document)
        and not NAMESPACE_FIELD.search(document)
        for document in DOCUMENT_SEPARATOR.split(manifest)
    )


# --- Evaluate: pure functions from Snapshot to Report ---

type Check = Callable[[Snapshot], Iterable[Finding]]

POSTGRES_IMAGE, POSTGRES_PORT = "postgres:17", 5432
REDIS_IMAGE, REDIS_PORT = "redis:7-alpine", 6379
PASSWORD_VARIABLE = "POSTGRES_PASSWORD"
IMAGE_VOLUME = PurePosixPath("/var/lib/postgresql/data")


def done(message: str, step: Step) -> Finding:
    return Finding(True, message, step)


def left(message: str, step: Step) -> Finding:
    return Finding(False, message, step)


def check_namespace(snapshot: Snapshot) -> Iterable[Finding]:
    namespace = snapshot.cluster.namespace
    if snapshot.cluster.namespace_exists:
        yield done(f"Namespace {namespace}", Step.NAMESPACE)
    else:
        yield left(f"Namespace {namespace} is missing", Step.NAMESPACE)


def check_config_map(snapshot: Snapshot) -> Iterable[Finding]:
    used = sorted(
        {name for workload in snapshot.cluster.lab_workloads for name in workload.config_maps}
    )
    if used:
        yield done(f"ConfigMap in use: {', '.join(used)}", Step.CONFIG_MAP)
    else:
        yield left("No workload uses a ConfigMap", Step.CONFIG_MAP)


def check_secret(snapshot: Snapshot) -> Iterable[Finding]:
    postgres = snapshot.cluster.postgres
    if postgres is None:
        yield left("PostgreSQL does not use a Secret yet", Step.SECRET)
    elif PASSWORD_VARIABLE in postgres.plain_env:
        yield left(f"{PASSWORD_VARIABLE} is plain text in {postgres.name}", Step.SECRET)
    elif postgres.secrets:
        names = ", ".join(sorted(postgres.secrets))
        yield done(f"PostgreSQL reads its credentials from Secret {names}", Step.SECRET)
    else:
        yield left(f"{postgres.name} does not use a Secret", Step.SECRET)


def check_postgres(snapshot: Snapshot) -> Iterable[Finding]:
    postgres = snapshot.cluster.postgres
    yield _check_workload(postgres, "PostgreSQL StatefulSet", POSTGRES_IMAGE, Step.POSTGRES)
    if snapshot.postgres_accepts_connections:
        yield done("PostgreSQL accepts connections", Step.POSTGRES)
    else:
        yield left("PostgreSQL does not accept connections", Step.POSTGRES)


def check_storage(snapshot: Snapshot) -> Iterable[Finding]:
    postgres = snapshot.cluster.postgres
    mounts = snapshot.cluster.claim_mounts.get(first_pod_name(postgres), ()) if postgres else ()
    if postgres is None or not mounts:
        yield left("PostgreSQL does not mount a PersistentVolumeClaim", Step.STORAGE)
        return
    data = PurePosixPath(postgres.plain_env.get("PGDATA", str(IMAGE_VOLUME)))
    holding_data = next((mount for mount in mounts if _keeps_data(mount.path, data)), None)
    if holding_data is None:
        paths = ", ".join(str(mount.path) for mount in mounts)
        yield left(f"The claim is mounted at {paths}, but the data is not kept there", Step.STORAGE)
    elif holding_data.claim not in snapshot.cluster.bound_claims:
        yield left(f"Claim {holding_data.claim} is not bound", Step.STORAGE)
    else:
        yield done(f"Claim {holding_data.claim} is bound and holds the data", Step.STORAGE)


def _keeps_data(mount: PurePosixPath, data: PurePosixPath) -> bool:
    """The image declares its own volume at IMAGE_VOLUME, which hides any mount above it."""
    hidden = data.is_relative_to(IMAGE_VOLUME) and not mount.is_relative_to(IMAGE_VOLUME)
    return data.is_relative_to(mount) and not hidden


def check_redis(snapshot: Snapshot) -> Iterable[Finding]:
    yield _check_workload(snapshot.cluster.redis, "Redis Deployment", REDIS_IMAGE, Step.REDIS)


def check_services(snapshot: Snapshot) -> Iterable[Finding]:
    cluster = snapshot.cluster
    yield _check_service(cluster, cluster.postgres, "PostgreSQL", POSTGRES_PORT)
    yield _check_service(cluster, cluster.redis, "Redis", REDIS_PORT)


def _check_service(cluster: Cluster, workload: Workload | None, title: str, port: int) -> Finding:
    services = [service for service in cluster.services if workload and service.targets(workload)]
    if not services:
        return left(f"No Service selects {title}", Step.SERVICES)
    for service in services:
        if service.ready_endpoints and port in service.endpoint_ports:
            return done(f"Service {service.name} reaches {title} on port {port}", Step.SERVICES)
    names = ", ".join(service.name for service in services)
    if not any(service.ready_endpoints for service in services):
        return left(f"Service {names} has no ready endpoints", Step.SERVICES)
    return left(f"Service {names} does not send traffic to port {port}", Step.SERVICES)


def check_backend(snapshot: Snapshot) -> Iterable[Finding]:
    yield _check_workload(snapshot.cluster.backend, "Backend Deployment", "http-echo", Step.BACKEND)


def _check_workload(workload: Workload | None, title: str, image: str, step: Step) -> Finding:
    if workload is None:
        return left(f"No {title} running {image}", step)
    if not workload.runs(image):
        return left(f"{title} runs {workload.image}, the scope says {image}", step)
    message = f"{title} {workload.name} ready: {workload.ready}/{workload.wanted}"
    return done(message, step) if workload.is_ready else left(message, step)


def check_manifests(snapshot: Snapshot) -> Iterable[Finding]:
    manifests = snapshot.manifests
    if manifests.count == 0:
        yield left("No YAML files in this folder yet", Step.MANIFESTS)
    elif not manifests.without_namespace:
        yield done("Every manifest names its namespace", Step.MANIFESTS)
    for path in manifests.without_namespace:
        yield left(f"{path} has a resource without a namespace", Step.MANIFESTS)


def check_node(snapshot: Snapshot) -> Iterable[Finding]:
    postgres = snapshot.cluster.postgres
    if postgres is None or not postgres.pinned_to_node:
        yield left("PostgreSQL can run on any node", Step.NODE)
    elif not postgres.is_ready:
        yield left("PostgreSQL is tied to a node, but is not ready there", Step.NODE)
    else:
        yield done("PostgreSQL is tied to a specific node", Step.NODE)


def check_isolation(snapshot: Snapshot) -> Iterable[Finding]:
    """Policies add up, so one open policy is enough to let other namespaces in."""
    postgres = snapshot.cluster.postgres
    applied = [
        policy
        for policy in snapshot.cluster.policies
        if postgres is not None and policy.selector.matches(postgres.labels)
    ]
    still_open = [policy.name for policy in applied if policy.open_beyond_namespace]
    if not applied:
        yield left("No NetworkPolicy protects PostgreSQL", Step.ISOLATION)
    elif still_open:
        names = ", ".join(still_open)
        yield left(f"NetworkPolicy {names} lets in other namespaces", Step.ISOLATION)
    else:
        names = ", ".join(policy.name for policy in applied)
        yield done(f"NetworkPolicy {names} is in place (test that it is enforced)", Step.ISOLATION)


SECTIONS: dict[str, tuple[Check, ...]] = {
    "Build": (
        check_namespace,
        check_config_map,
        check_secret,
        check_postgres,
        check_storage,
        check_redis,
        check_services,
        check_backend,
        check_manifests,
    ),
    "Challenges": (check_node, check_isolation),
}


def evaluate(snapshot: Snapshot) -> Report:
    return Report(
        tuple(
            Section(title, tuple(finding for check in checks for finding in check(snapshot)))
            for title, checks in SECTIONS.items()
        )
    )


# --- Render ---

GREEN, YELLOW, BOLD, RESET = "\033[32m", "\033[33m", "\033[1m", "\033[0m"


def render(report: Report, *, colour: bool) -> str:
    summary = f"{report.done_count} done, {report.left_count} left."
    blocks = [_render_section(section, colour) for section in report.sections]
    return "\n\n".join([*blocks, f"{_paint(summary, BOLD, colour)} Steps are in README.md"])


def _render_section(section: Section, colour: bool) -> str:
    lines = [_render_finding(finding, colour) for finding in section.findings]
    return "\n".join([_paint(section.title, BOLD, colour), *lines])


def _render_finding(finding: Finding, colour: bool) -> str:
    if finding.done:
        return f"  {_paint('[done]', GREEN, colour)} {finding.message}"
    return f"  {_paint('[left]', YELLOW, colour)} {finding.message}  -> step {finding.step}"


def _paint(text: str, code: str, colour: bool) -> str:
    return f"{code}{text}{RESET}" if colour else text


# --- Command line ---

PROJECT = Path(__file__).resolve().parent


def main() -> int:
    parse_arguments()
    try:
        report = evaluate(gather())
    except CheckerError as error:
        print(error, file=sys.stderr)
        return 2
    print(render(report, colour=sys.stdout.isatty()))
    return 1 if report.left_count else 0


def parse_arguments() -> None:
    """Offers --help and rejects anything else."""
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()


def gather() -> Snapshot:
    kubectl = Kubectl.for_cluster(
        os.environ.get("CLUSTER", "minikube"), os.environ.get("LAB_NS", "lab03")
    )
    cluster = kubectl.read_cluster()
    postgres = cluster.postgres
    return Snapshot(
        cluster=cluster,
        postgres_accepts_connections=postgres is not None
        and postgres.ready > 0
        and kubectl.postgres_accepts_connections(first_pod_name(postgres)),
        manifests=read_manifests(PROJECT),
    )


if __name__ == "__main__":
    sys.exit(main())
