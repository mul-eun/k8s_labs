#!/usr/bin/env python3
"""Shows what is done and what is left in README.md. Never changes cluster resources.

Exit codes: 0 all done, 1 work left, 2 could not check.
Environment: FRONTEND_NS, BACKEND_NS, CLUSTER (default: frontend, backend, minikube).

It works in three phases: gather a Snapshot, evaluate it into a Report, render the Report.
To add a check, write a function and list it in SECTIONS.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum, IntEnum, auto
from pathlib import Path
from typing import Any

# --- Model: the playground as the checks see it ---


class CheckerError(Exception):
    """The state could not be read, so no verdict is possible."""


class Step(IntEnum):
    """Step numbers in README.md."""

    NAMESPACES = 1
    FRONTEND = 2
    BACKEND = 3
    SERVICE = 4
    CURL_POD = 5
    CLEAN_UP = 6


class ProbeOutcome(Enum):
    REPLIED = auto()
    NAME_NOT_RESOLVED = auto()
    CONNECTION_FAILED = auto()
    HTTP_ERROR = auto()
    TIMED_OUT = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class Scope:
    frontend: str
    backend: str

    @property
    def namespaces(self) -> tuple[str, str]:
        return (self.frontend, self.backend)


@dataclass(frozen=True)
class Deployment:
    namespace: str
    name: str
    image: str
    wanted: int
    ready: int

    def has_ready_replicas(self, minimum: int) -> bool:
        return self.wanted >= minimum and self.ready >= self.wanted


@dataclass(frozen=True)
class Service:
    namespace: str
    name: str
    type: str
    port: int
    ready_endpoints: int

    @property
    def url(self) -> str:
        return f"http://{self.name}.{self.namespace}.svc.cluster.local:{self.port}"


@dataclass(frozen=True)
class Pod:
    namespace: str
    name: str
    image: str
    running: bool


@dataclass(frozen=True)
class Cluster:
    scope: Scope
    namespaces: frozenset[str]
    deployments: tuple[Deployment, ...]
    services: tuple[Service, ...]
    pods: tuple[Pod, ...]

    @property
    def frontend(self) -> Deployment | None:
        return self._deployment(self.scope.frontend, "nginx")

    @property
    def api(self) -> Deployment | None:
        return self._deployment(self.scope.backend, "http-echo")

    @property
    def api_service(self) -> Service | None:
        candidates = (
            service
            for service in self.services
            if service.namespace == self.scope.backend and service.type == "ClusterIP"
        )
        return next(candidates, None)

    @property
    def curl_pod(self) -> Pod | None:
        candidates = (
            pod
            for pod in self.pods
            if pod.namespace == self.scope.frontend
            and pod.running
            and "curlimages/curl" in pod.image
        )
        return next(candidates, None)

    def _deployment(self, namespace: str, image: str) -> Deployment | None:
        candidates = (
            deployment
            for deployment in self.deployments
            if deployment.namespace == namespace and image in deployment.image
        )
        return next(candidates, None)


@dataclass(frozen=True)
class Snapshot:
    """Everything the checks need, gathered before any of them runs."""

    cluster: Cluster
    probe: ProbeOutcome | None
    manifests_without_namespace: tuple[str, ...]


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

CURL_OUTCOMES: dict[int, ProbeOutcome] = {
    0: ProbeOutcome.REPLIED,
    6: ProbeOutcome.NAME_NOT_RESOLVED,
    7: ProbeOutcome.CONNECTION_FAILED,
    22: ProbeOutcome.HTTP_ERROR,
    28: ProbeOutcome.TIMED_OUT,
}


class Kubectl:
    """Bound to one context, so a context switch elsewhere cannot redirect a running check."""

    def __init__(self, context: str) -> None:
        self._context = context

    @classmethod
    def for_cluster(cls, expected: str) -> "Kubectl":
        config = _read_json(["config", "view", "--minify"])
        current = config["contexts"][0]
        actual = current["context"]["cluster"]
        if actual != expected:
            raise CheckerError(
                f"Current cluster is '{actual}', expected '{expected}'. "
                "Switch context, or set CLUSTER."
            )
        return cls(current["name"])

    def read_cluster(self, scope: Scope) -> Cluster:
        return Cluster(
            scope=scope,
            namespaces=frozenset(item["metadata"]["name"] for item in self._list("namespaces")),
            deployments=tuple(
                _to_deployment(item) for item in self._list_in_scope("deployments", scope)
            ),
            services=self._read_services(scope),
            pods=tuple(_to_pod(item) for item in self._list_in_scope("pods", scope)),
        )

    def probe(self, pod: Pod, service: Service) -> ProbeOutcome:
        curl = ["curl", "-sSf", "-o", "/dev/null", "-m", "5", service.url]
        result = _run([*self._target, "exec", pod.name, "-n", pod.namespace, "--", *curl])
        return CURL_OUTCOMES.get(result.returncode, ProbeOutcome.UNKNOWN)

    @property
    def _target(self) -> list[str]:
        return ["--context", self._context, "--request-timeout=10s"]

    def _read_services(self, scope: Scope) -> tuple[Service, ...]:
        endpoints = _count_ready_endpoints(self._list_in_scope("endpointslices", scope))
        return tuple(
            _to_service(item, endpoints) for item in self._list_in_scope("services", scope)
        )

    def _list_in_scope(self, resource: str, scope: Scope) -> list[Json]:
        return [
            item for namespace in scope.namespaces for item in self._list(resource, "-n", namespace)
        ]

    def _list(self, resource: str, *options: str) -> list[Json]:
        items: list[Json] = _read_json([*self._target, "get", resource, *options])["items"]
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


def _to_deployment(item: Json) -> Deployment:
    return Deployment(
        namespace=item["metadata"]["namespace"],
        name=item["metadata"]["name"],
        image=item["spec"]["template"]["spec"]["containers"][0]["image"],
        wanted=item["spec"]["replicas"],
        ready=item["status"].get("readyReplicas", 0),
    )


def _to_pod(item: Json) -> Pod:
    return Pod(
        namespace=item["metadata"]["namespace"],
        name=item["metadata"]["name"],
        image=item["spec"]["containers"][0]["image"],
        running=item["status"].get("phase") == "Running",
    )


def _to_service(item: Json, endpoints: Counter[tuple[str, str]]) -> Service:
    namespace, name = item["metadata"]["namespace"], item["metadata"]["name"]
    ports = item["spec"].get("ports") or [{"port": 80}]
    return Service(
        namespace=namespace,
        name=name,
        type=item["spec"]["type"],
        port=ports[0]["port"],
        ready_endpoints=endpoints[namespace, name],
    )


def _count_ready_endpoints(slices: list[Json]) -> Counter[tuple[str, str]]:
    counts: Counter[tuple[str, str]] = Counter()
    for item in slices:
        service = item["metadata"].get("labels", {}).get(SERVICE_NAME_LABEL, "")
        ready = sum(
            endpoint.get("conditions", {}).get("ready") is True
            for endpoint in item.get("endpoints") or []
        )
        counts[item["metadata"]["namespace"], service] += ready
    return counts


NAMESPACE_KIND = re.compile(r"^kind: Namespace\s*$", re.MULTILINE)
NAMESPACE_FIELD = re.compile(r"^  namespace:", re.MULTILINE)


def find_manifests_without_namespace(project: Path) -> tuple[str, ...]:
    return tuple(
        str(path.relative_to(project))
        for path in sorted(project.rglob("*.y*ml"))
        if _lacks_namespace(path.read_text())
    )


def _lacks_namespace(manifest: str) -> bool:
    return not NAMESPACE_KIND.search(manifest) and not NAMESPACE_FIELD.search(manifest)


# --- Evaluate: pure functions from Snapshot to Report ---

type Check = Callable[[Snapshot], Iterable[Finding]]

FRONTEND_REPLICAS = 2
BACKEND_REPLICAS = 3

PROBE_FAILURES: dict[ProbeOutcome, tuple[str, Step]] = {
    ProbeOutcome.NAME_NOT_RESOLVED: ("curl error 6: the name does not resolve", Step.CURL_POD),
    ProbeOutcome.CONNECTION_FAILED: (
        "curl error 7: the name resolves, but the connection fails",
        Step.SERVICE,
    ),
    ProbeOutcome.HTTP_ERROR: ("curl error 22: the API replied with an HTTP error", Step.BACKEND),
    ProbeOutcome.TIMED_OUT: ("curl error 28: timed out", Step.CURL_POD),
    ProbeOutcome.UNKNOWN: ("The connectivity test failed", Step.CURL_POD),
}


def done(message: str, step: Step) -> Finding:
    return Finding(True, message, step)


def left(message: str, step: Step) -> Finding:
    return Finding(False, message, step)


def check_namespaces(snapshot: Snapshot) -> Iterable[Finding]:
    for namespace in snapshot.cluster.scope.namespaces:
        if namespace in snapshot.cluster.namespaces:
            yield done(f"Namespace {namespace}", Step.NAMESPACES)
        else:
            yield left(f"Namespace {namespace} is missing", Step.NAMESPACES)


def check_frontend_replicas(snapshot: Snapshot) -> Iterable[Finding]:
    frontend = snapshot.cluster.frontend
    if frontend is None:
        yield left(f"No nginx Deployment in {snapshot.cluster.scope.frontend}", Step.FRONTEND)
        return
    message = f"Frontend replicas ready: {frontend.ready}/{frontend.wanted}"
    if frontend.has_ready_replicas(FRONTEND_REPLICAS):
        yield done(message, Step.FRONTEND)
    else:
        yield left(f"{message} (need {FRONTEND_REPLICAS})", Step.FRONTEND)


def check_frontend_image(snapshot: Snapshot) -> Iterable[Finding]:
    frontend = snapshot.cluster.frontend
    if frontend is None:
        return
    if "alpine" in frontend.image:
        yield done(f"Frontend image {frontend.image}", Step.FRONTEND)
    else:
        yield left(
            f"Frontend image is {frontend.image}, the scope says nginx:alpine", Step.FRONTEND
        )


def check_backend_replicas(snapshot: Snapshot) -> Iterable[Finding]:
    api = snapshot.cluster.api
    if api is None:
        yield left(f"No http-echo Deployment in {snapshot.cluster.scope.backend}", Step.BACKEND)
        return
    message = f"Backend replicas ready: {api.ready}/{api.wanted}"
    if api.has_ready_replicas(BACKEND_REPLICAS):
        yield done(message, Step.BACKEND)
    else:
        yield left(f"{message} (need at least {BACKEND_REPLICAS})", Step.BACKEND)


def check_service(snapshot: Snapshot) -> Iterable[Finding]:
    service = snapshot.cluster.api_service
    if service is None:
        yield left(f"No ClusterIP Service in {snapshot.cluster.scope.backend}", Step.SERVICE)
        return
    yield done(f"ClusterIP Service {service.name}", Step.SERVICE)

    ready_pods = snapshot.cluster.api.ready if snapshot.cluster.api else 0
    if service.ready_endpoints == ready_pods > 0:
        yield done(f"Service has {ready_pods} endpoints, one per ready pod", Step.SERVICE)
    else:
        yield left(
            f"Service has {service.ready_endpoints} endpoints for {ready_pods} ready pods",
            Step.SERVICE,
        )


def check_curl_pod(snapshot: Snapshot) -> Iterable[Finding]:
    pod = snapshot.cluster.curl_pod
    if pod is None:
        yield left(
            f"No running curlimages/curl pod in {snapshot.cluster.scope.frontend}", Step.CURL_POD
        )
    else:
        yield done(f"Curl pod {pod.name} is running", Step.CURL_POD)


def check_connectivity(snapshot: Snapshot) -> Iterable[Finding]:
    service = snapshot.cluster.api_service
    if snapshot.probe is None or service is None:
        yield left("Connectivity test needs the Service and the curl pod", Step.CURL_POD)
    elif snapshot.probe is ProbeOutcome.REPLIED:
        yield done(f"API replies at {service.url}", Step.CURL_POD)
    else:
        yield left(*PROBE_FAILURES[snapshot.probe])


def check_stray_services(snapshot: Snapshot) -> Iterable[Finding]:
    strays = [service for service in snapshot.cluster.services if service.ready_endpoints == 0]
    if not strays:
        yield done("No Services without endpoints", Step.CLEAN_UP)
    for service in strays:
        yield left(f"Service {service.name} in {service.namespace} has no endpoints", Step.CLEAN_UP)


def check_manifests(snapshot: Snapshot) -> Iterable[Finding]:
    if not snapshot.manifests_without_namespace:
        yield done("Every manifest names its namespace", Step.CLEAN_UP)
    for manifest in snapshot.manifests_without_namespace:
        yield left(f"{manifest} has no namespace", Step.CLEAN_UP)


SECTIONS: dict[str, tuple[Check, ...]] = {
    "Build": (
        check_namespaces,
        check_frontend_replicas,
        check_frontend_image,
        check_backend_replicas,
        check_service,
        check_curl_pod,
        check_connectivity,
    ),
    "Clean up": (check_stray_services, check_manifests),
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
    scope = Scope(
        frontend=os.environ.get("FRONTEND_NS", "frontend"),
        backend=os.environ.get("BACKEND_NS", "backend"),
    )
    kubectl = Kubectl.for_cluster(os.environ.get("CLUSTER", "minikube"))
    cluster = kubectl.read_cluster(scope)
    pod, service = cluster.curl_pod, cluster.api_service
    return Snapshot(
        cluster=cluster,
        probe=kubectl.probe(pod, service) if pod and service else None,
        manifests_without_namespace=find_manifests_without_namespace(PROJECT),
    )


if __name__ == "__main__":
    sys.exit(main())
