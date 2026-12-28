#!/usr/bin/env python3
"""Shows what is done and what is left in README.md. Never changes cluster resources.

Exit codes: 0 all done, 1 work left, 2 could not check.
Environment: LAB_NS, CLUSTER (default: lab02, lab02).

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
from pathlib import Path
from typing import Any

# --- Model: the lab as the checks see it ---


class CheckerError(Exception):
    """The state could not be read, so no verdict is possible."""


class Step(IntEnum):
    """Step numbers in README.md."""

    CLUSTER = 1
    NODES = 2
    WEB = 3
    BATCH = 4
    LOG_AGENT = 5
    RESOURCES = 6
    MANIFESTS = 7
    PRIORITY = 10
    LIMIT_RANGE = 12
    CLEAN_UP = 14


@dataclass(frozen=True)
class Taint:
    key: str
    value: str
    effect: str

    def __str__(self) -> str:
        name = f"{self.key}={self.value}" if self.value else self.key
        return f"{name}:{self.effect}"


CONTROL_PLANE = "node-role.kubernetes.io/control-plane"
WORKLOAD_LABEL = "workload"
GENERAL, BATCH = "general", "batch"
BATCH_TAINT = Taint(WORKLOAD_LABEL, BATCH, "NoSchedule")


@dataclass(frozen=True)
class Node:
    name: str
    labels: Mapping[str, str]
    taints: frozenset[Taint]
    ready: bool

    @property
    def is_control_plane(self) -> bool:
        return CONTROL_PLANE in self.labels

    @property
    def workload(self) -> str | None:
        return self.labels.get(WORKLOAD_LABEL)


@dataclass(frozen=True)
class Workload:
    name: str
    image: str
    wanted: int
    ready: int
    keeps_replicas_apart: bool
    chooses_node: bool
    containers_without_resources: tuple[str, ...]

    @property
    def is_ready(self) -> bool:
        return self.wanted > 0 and self.ready >= self.wanted

    def runs(self, image: str) -> bool:
        return self.image.rsplit("/", 1)[-1] == image


@dataclass(frozen=True)
class Pod:
    name: str
    owner: str | None
    node: str | None
    healthy: bool


@dataclass(frozen=True)
class Manifests:
    count: int
    without_namespace: tuple[str, ...]


@dataclass(frozen=True)
class Cluster:
    namespace: str
    namespace_exists: bool
    nodes: tuple[Node, ...]
    deployments: Mapping[str, Workload]
    daemon_sets: Mapping[str, Workload]
    pods: tuple[Pod, ...]
    priority_classes: tuple[str, ...]
    default_limit_ranges: tuple[str, ...]
    scheduler_ready: bool
    has_metrics: bool

    @property
    def workers(self) -> tuple[Node, ...]:
        return tuple(node for node in self.nodes if not node.is_control_plane)

    @property
    def web(self) -> Workload | None:
        return self.deployments.get("web")

    @property
    def batch(self) -> Workload | None:
        return self.deployments.get("batch")

    @property
    def log_agent(self) -> Workload | None:
        return self.daemon_sets.get("log-agent")

    def nodes_running(self, workload: str) -> list[str]:
        """One entry per healthy pod, so a node that runs two pods is listed twice."""
        return [pod.node for pod in self.pods if pod.owner == workload and pod.healthy and pod.node]


@dataclass(frozen=True)
class Snapshot:
    """Everything the checks need, gathered before any of them runs."""

    cluster: Cluster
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
HOSTNAME_LABEL = "kubernetes.io/hostname"
REQUIRED = "requiredDuringSchedulingIgnoredDuringExecution"
METRICS_PATH = "/apis/metrics.k8s.io/v1beta1/nodes"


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
        scoped = ("-n", self._namespace)
        namespaces = self._list("namespaces")
        return Cluster(
            namespace=self._namespace,
            namespace_exists=any(
                item["metadata"]["name"] == self._namespace for item in namespaces
            ),
            nodes=tuple(_to_node(item) for item in self._list("nodes")),
            deployments={
                item["metadata"]["name"]: _to_workload(
                    item, item["spec"]["replicas"], item["status"].get("readyReplicas", 0)
                )
                for item in self._list("deployments", *scoped)
            },
            daemon_sets={
                item["metadata"]["name"]: _to_workload(
                    item,
                    item["status"].get("desiredNumberScheduled", 0),
                    item["status"].get("numberReady", 0),
                )
                for item in self._list("daemonsets", *scoped)
            },
            pods=tuple(_to_pod(item) for item in self._list("pods", *scoped)),
            priority_classes=tuple(
                item["metadata"]["name"]
                for item in self._list("priorityclasses")
                if not item["metadata"]["name"].startswith("system-") and item["value"] > 0
            ),
            default_limit_ranges=tuple(
                item["metadata"]["name"]
                for item in self._list("limitranges", *scoped)
                if any(_sets_defaults(limit) for limit in item["spec"]["limits"])
            ),
            scheduler_ready=any(
                _is_ready(item)
                for item in self._list(
                    "pods", "-n", "kube-system", "-l", "component=kube-scheduler"
                )
            ),
            has_metrics=self._has_metrics(),
        )

    def _has_metrics(self) -> bool:
        result = _run([*self._target, "get", "--raw", METRICS_PATH])
        return result.returncode == 0 and bool(json.loads(result.stdout).get("items"))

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


def _is_ready(item: Json) -> bool:
    return any(
        condition["type"] == "Ready" and condition["status"] == "True"
        for condition in item["status"].get("conditions", [])
    )


def _to_node(item: Json) -> Node:
    return Node(
        name=item["metadata"]["name"],
        labels=item["metadata"].get("labels", {}),
        taints=frozenset(
            Taint(taint["key"], taint.get("value", ""), taint["effect"])
            for taint in item["spec"].get("taints", [])
        ),
        ready=_is_ready(item),
    )


def _to_workload(item: Json, wanted: int, ready: int) -> Workload:
    pod = item["spec"]["template"]["spec"]
    return Workload(
        name=item["metadata"]["name"],
        image=pod["containers"][0]["image"],
        wanted=wanted,
        ready=ready,
        keeps_replicas_apart=_keeps_replicas_apart(pod),
        chooses_node=_chooses_node(pod),
        containers_without_resources=tuple(
            container["name"]
            for container in pod["containers"]
            if not _has_resources(container.get("resources", {}))
        ),
    )


def _keeps_replicas_apart(pod: Json) -> bool:
    rules = pod.get("affinity", {}).get("podAntiAffinity", {}).get(REQUIRED, [])
    return any(rule["topologyKey"] == HOSTNAME_LABEL for rule in rules)


def _chooses_node(pod: Json) -> bool:
    required = pod.get("affinity", {}).get("nodeAffinity", {}).get(REQUIRED)
    return bool(pod.get("nodeSelector") or required)


def _has_resources(resources: Json) -> bool:
    return all(
        name in resources.get(kind, {})
        for kind in ("requests", "limits")
        for name in ("cpu", "memory")
    )


def _sets_defaults(limit: Json) -> bool:
    has_defaults = bool(limit.get("default") or limit.get("defaultRequest"))
    return limit["type"] == "Container" and has_defaults


def _to_pod(item: Json) -> Pod:
    metadata = item["metadata"]
    return Pod(
        name=metadata["name"],
        owner=_workload_name(metadata),
        node=item["spec"].get("nodeName"),
        healthy=item["status"].get("phase") == "Succeeded"
        or (_is_ready(item) and "deletionTimestamp" not in metadata),
    )


def _workload_name(metadata: Json) -> str | None:
    """A Deployment owns its pods through a ReplicaSet named <deployment>-<template hash>."""
    owner = next(iter(metadata.get("ownerReferences", [])), None)
    if owner is None:
        return None
    name: str = owner["name"]
    return name.rsplit("-", 1)[0] if owner["kind"] == "ReplicaSet" else name


DOCUMENT_SEPARATOR = re.compile(r"^---.*$", re.MULTILINE)
RESOURCE_KIND = re.compile(r"^kind:", re.MULTILINE)
CLUSTER_WIDE_KIND = re.compile(r"^kind: (Namespace|PriorityClass|Node)\s*$", re.MULTILINE)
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
        and not CLUSTER_WIDE_KIND.search(document)
        and not NAMESPACE_FIELD.search(document)
        for document in DOCUMENT_SEPARATOR.split(manifest)
    )


# --- Evaluate: pure functions from Snapshot to Report ---

type Check = Callable[[Snapshot], Iterable[Finding]]

NODE_COUNT, WORKER_COUNT = 4, 3
WEB_REPLICAS = 2
WEB_IMAGE, BUSYBOX_IMAGE = "nginx:alpine", "busybox:stable"


def done(message: str, step: Step) -> Finding:
    return Finding(True, message, step)


def left(message: str, step: Step) -> Finding:
    return Finding(False, message, step)


def check_cluster(snapshot: Snapshot) -> Iterable[Finding]:
    cluster = snapshot.cluster
    ready = sum(node.ready for node in cluster.nodes)
    message = f"Nodes ready: {ready}/{len(cluster.nodes)}, {len(cluster.workers)} of them workers"
    if ready == len(cluster.nodes) == NODE_COUNT and len(cluster.workers) == WORKER_COUNT:
        yield done(message, Step.CLUSTER)
    else:
        yield left(f"{message} (need {NODE_COUNT} nodes, {WORKER_COUNT} workers)", Step.CLUSTER)


def check_namespace(snapshot: Snapshot) -> Iterable[Finding]:
    namespace = snapshot.cluster.namespace
    if snapshot.cluster.namespace_exists:
        yield done(f"Namespace {namespace}", Step.NODES)
    else:
        yield left(f"Namespace {namespace} is missing", Step.NODES)


def check_labels(snapshot: Snapshot) -> Iterable[Finding]:
    labels = sorted(node.workload or "none" for node in snapshot.cluster.workers)
    if labels == [BATCH, GENERAL, GENERAL]:
        yield done("Workers are labelled: two general, one batch", Step.NODES)
    else:
        found = ", ".join(labels) or "no workers"
        yield left(f"Worker '{WORKLOAD_LABEL}' labels: {found}", Step.NODES)


def check_taints(snapshot: Snapshot) -> Iterable[Finding]:
    batch_nodes = [node for node in snapshot.cluster.workers if node.workload == BATCH]
    if batch_nodes and all(BATCH_TAINT in node.taints for node in batch_nodes):
        yield done("The batch worker is tainted", Step.NODES)
    else:
        yield left(f"No batch worker with the taint {BATCH_TAINT}", Step.NODES)

    control_planes = [node for node in snapshot.cluster.nodes if node.is_control_plane]
    expected = Taint(CONTROL_PLANE, "", "NoSchedule")
    if control_planes and all(expected in node.taints for node in control_planes):
        yield done("The control plane is tainted", Step.NODES)
    else:
        yield left(f"The control plane does not have the taint {expected}", Step.NODES)


def check_web(snapshot: Snapshot) -> Iterable[Finding]:
    web = snapshot.cluster.web
    yield _check_workload(web, "Deployment web", WEB_IMAGE, Step.WEB, wanted=WEB_REPLICAS)
    if web is None:
        return
    nodes = snapshot.cluster.nodes_running(web.name)
    if not web.keeps_replicas_apart:
        yield left("Nothing stops two web pods from sharing a node", Step.WEB)
    elif len(set(nodes)) < len(nodes):
        yield left("Two web pods share a node", Step.WEB)
    else:
        yield done("Web pods can never share a node", Step.WEB)


def check_batch(snapshot: Snapshot) -> Iterable[Finding]:
    cluster = snapshot.cluster
    yield _check_workload(cluster.batch, "Deployment batch", BUSYBOX_IMAGE, Step.BATCH)
    if cluster.batch is None:
        return
    batch_nodes = {node.name for node in cluster.workers if node.workload == BATCH}
    used = set(cluster.nodes_running(cluster.batch.name))
    if not cluster.batch.chooses_node:
        yield left("Batch does not ask for the batch worker, so it could run elsewhere", Step.BATCH)
    elif not used or not used <= batch_nodes:
        yield left(f"Batch runs on: {', '.join(sorted(used)) or 'no node'}", Step.BATCH)
    else:
        yield done("Batch runs only on the batch worker", Step.BATCH)


def check_log_agent(snapshot: Snapshot) -> Iterable[Finding]:
    cluster = snapshot.cluster
    agent = cluster.log_agent
    yield _check_workload(agent, "DaemonSet log-agent", BUSYBOX_IMAGE, Step.LOG_AGENT)
    if agent is None:
        return
    missing = {node.name for node in cluster.nodes} - set(cluster.nodes_running(agent.name))
    if missing:
        yield left(f"No healthy log-agent on: {', '.join(sorted(missing))}", Step.LOG_AGENT)
    else:
        yield done("log-agent runs on every node", Step.LOG_AGENT)


def _check_workload(
    workload: Workload | None, title: str, image: str, step: Step, wanted: int | None = None
) -> Finding:
    if workload is None:
        return left(f"{title} is missing", step)
    if not workload.runs(image):
        return left(f"{title} runs {workload.image}, the scope says {image}", step)
    message = f"{title} ready: {workload.ready}/{workload.wanted}"
    if wanted is not None and workload.wanted != wanted:
        return left(f"{message} (need {wanted} replicas)", step)
    return done(message, step) if workload.is_ready else left(message, step)


def check_resources(snapshot: Snapshot) -> Iterable[Finding]:
    cluster = snapshot.cluster
    found = [work for work in (cluster.web, cluster.batch, cluster.log_agent) if work is not None]
    incomplete = [work.name for work in found if work.containers_without_resources]
    if not found:
        yield left("No workloads to set requests and limits on yet", Step.RESOURCES)
    elif incomplete:
        yield left(
            f"CPU or memory requests or limits are missing in: {', '.join(incomplete)}",
            Step.RESOURCES,
        )
    else:
        names = ", ".join(work.name for work in found)
        yield done(f"Requests and limits are set in: {names}", Step.RESOURCES)


def check_metrics(snapshot: Snapshot) -> Iterable[Finding]:
    if snapshot.cluster.has_metrics:
        yield done("kubectl top has data", Step.RESOURCES)
    else:
        yield left("kubectl top has no data (a new metrics-server needs a minute)", Step.RESOURCES)


def check_manifests(snapshot: Snapshot) -> Iterable[Finding]:
    manifests = snapshot.manifests
    if manifests.count == 0:
        yield left("No YAML files in this folder yet", Step.MANIFESTS)
    elif not manifests.without_namespace:
        yield done("Every manifest names its namespace", Step.MANIFESTS)
    for path in manifests.without_namespace:
        yield left(f"{path} has a resource without a namespace", Step.MANIFESTS)


def check_priority(snapshot: Snapshot) -> Iterable[Finding]:
    names = snapshot.cluster.priority_classes
    if names:
        yield done(f"PriorityClass above the default: {', '.join(names)}", Step.PRIORITY)
    else:
        yield left("No PriorityClass of your own with a value above 0", Step.PRIORITY)


def check_limit_range(snapshot: Snapshot) -> Iterable[Finding]:
    names = snapshot.cluster.default_limit_ranges
    if names:
        yield done(f"LimitRange with container defaults: {', '.join(names)}", Step.LIMIT_RANGE)
    else:
        yield left("No LimitRange sets container defaults", Step.LIMIT_RANGE)


def check_scheduler(snapshot: Snapshot) -> Iterable[Finding]:
    if snapshot.cluster.scheduler_ready:
        yield done("The scheduler is running", Step.CLEAN_UP)
    else:
        yield left("The scheduler is not running", Step.CLEAN_UP)


def check_stray_taints(snapshot: Snapshot) -> Iterable[Finding]:
    strays = [
        (node.name, taint)
        for node in snapshot.cluster.workers
        for taint in sorted(node.taints, key=str)
        if not (taint == BATCH_TAINT and node.workload == BATCH)
    ]
    if not strays:
        yield done("No unplanned taints on the workers", Step.CLEAN_UP)
    for name, taint in strays:
        yield left(f"{name} still has the taint {taint}", Step.CLEAN_UP)


def check_stuck_pods(snapshot: Snapshot) -> Iterable[Finding]:
    stuck = [pod.name for pod in snapshot.cluster.pods if not pod.healthy]
    if not stuck:
        yield done("No stuck pods", Step.CLEAN_UP)
    for name in stuck:
        yield left(f"Pod {name} is not ready", Step.CLEAN_UP)


SECTIONS: dict[str, tuple[Check, ...]] = {
    "Build": (
        check_cluster,
        check_namespace,
        check_labels,
        check_taints,
        check_web,
        check_batch,
        check_log_agent,
        check_resources,
        check_metrics,
        check_manifests,
    ),
    "Challenges": (check_priority, check_limit_range),
    "Clean up": (check_scheduler, check_stray_taints, check_stuck_pods),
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
        os.environ.get("CLUSTER", "lab02"), os.environ.get("LAB_NS", "lab02")
    )
    return Snapshot(cluster=kubectl.read_cluster(), manifests=read_manifests(PROJECT))


if __name__ == "__main__":
    sys.exit(main())
