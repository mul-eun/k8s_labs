# 02: Who runs where?

Decide which node each pod runs on, then break things and watch the cluster repair itself.

Each step says what to reach, why it matters, and which docs to read. It does not give the solution.
Run `./check.py` at any point to see what is done and what is left.

**You need:** [kubectl](https://kubernetes.io/docs/tasks/tools/), Python 3.12 or newer, and one of these clusters:
- **minikube:** [minikube](https://minikube.sigs.k8s.io/docs/start/) and [Docker](https://docs.docker.com/get-started/get-docker/)
- **Your own kubeadm cluster:** one control plane and three workers. With a single node, add [simulated workers](../simulated-workers).

Images: `nginx:alpine`, `busybox:stable`

> **Use a separate cluster.** This lab breaks nodes and stops the scheduler, so do not run it on a cluster you care about. The script expects a cluster named `lab02`. For another name, set `CLUSTER`: a kubeadm cluster is usually `CLUSTER=kubernetes ./check.py`.

## Build

### 1. Cluster
- **Goal:** 4 nodes, all ready: one control plane and three workers.
- **With minikube:** use a profile named `lab02` and the Docker driver. With qemu2's built-in network, the nodes cannot reach each other.
- **With one kubeadm node:** follow [simulated workers](../simulated-workers), which also covers `metrics-server` for step 6.
- **Why:** scheduling only gets interesting when the scheduler has a choice.
- **Docs:** [minikube multi-node](https://minikube.sigs.k8s.io/docs/tutorials/multi_node/), [minikube start](https://minikube.sigs.k8s.io/docs/commands/start/), [qemu2 networking](https://minikube.sigs.k8s.io/docs/drivers/qemu/)
- **Think about:** which cluster does `kubectl` talk to after you create a second one?

### 2. Namespace, labels and taints
- **Goal:** a `lab02` namespace. Label workers 1 and 2 `workload=general`, and worker 3 `workload=batch`. Taint worker 3 with `workload=batch:NoSchedule`. Taint the control plane too, if it is not already.
- **Why:** a label lets pods choose a node. A taint lets a node refuse pods.
- **Docs:** [Labels and selectors](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/), [Taints and Tolerations](https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/), [node-role.kubernetes.io/control-plane](https://kubernetes.io/docs/reference/labels-annotations-taints/#node-role-kubernetes-io-control-plane-taint)
- **Think about:** what happens to pods that already run on a node when you add a `NoSchedule` taint?

### 3. Web
- **Goal:** an `nginx:alpine` Deployment named `web` with 2 replicas that can never share a node.
- **Why:** losing one node should not take down every replica.
- **Docs:** [Pod affinity and anti-affinity](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#inter-pod-affinity-and-anti-affinity)
- **Think about:** what is the difference between `required...` and `preferred...`?

### 4. Batch
- **Goal:** a `busybox:stable` Deployment named `batch` that runs only on worker 3. Any command that keeps running will do.
- **Why:** some work needs its own machine, away from everything else.
- **Docs:** [Assigning Pods to Nodes](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/), [Taints and Tolerations](https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/)
- **Think about:** why is a toleration not enough?

### 5. Log agent
- **Goal:** a `busybox:stable` DaemonSet named `log-agent` with a pod on all four nodes, including the tainted ones.
- **Why:** node-level tools, such as log collectors, need exactly one pod on every node.
- **Docs:** [DaemonSet](https://kubernetes.io/docs/concepts/workloads/controllers/daemonset/)
- **Think about:** which tolerations does a DaemonSet pod get for free?

### 6. Requests and limits
- **Goal:** CPU and memory requests and limits on every container in this lab, and a `metrics-server` that lets you compare them with `kubectl top`.
- **Why:** the scheduler places pods by their requests, not by what they really use. Limits cap what they can use.
- **Docs:** [Resource Management](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/), [Resource metrics pipeline](https://kubernetes.io/docs/tasks/debug/debug-cluster/resource-metrics-pipeline/), [minikube addons](https://minikube.sigs.k8s.io/docs/handbook/addons/)
- **Think about:** what does "Allocatable" say in `kubectl describe node`? With minikube's Docker driver, every node may report the whole machine.

### 7. Manifests
- **Goal:** every workload lives in a YAML file in this folder, and each namespaced resource names its namespace.
- **Why:** you will break this lab several times. Files let you put it back.

## Challenges

Predict the result before you try each one. The script checks 10 and 12, which leave something behind in the cluster. The others are for you to observe.

### 8. Scale web to 3
- **Question:** where does the third pod go, and which event tells you why?
- **Docs:** [kube-scheduler](https://kubernetes.io/docs/concepts/scheduling-eviction/kube-scheduler/), [Debug Pods](https://kubernetes.io/docs/tasks/debug/debug-application/debug-pods/)
- **Watch:** the event gives a reason for each node. Match each reason to something you did.
- **Afterwards:** scale back to 2.

### 9. Use more memory than the limit
- **Question:** what stops the container, and what happens next? Find the reason and the exit code.
- **Docs:** [Assign Memory Resources](https://kubernetes.io/docs/tasks/configure-pod-container/assign-memory-resource/), [Determine the Reason for Pod Failure](https://kubernetes.io/docs/tasks/debug/debug-application/determine-reason-pod-failure/), [kubectl logs](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_logs/)
- **Watch:** print a line, wait about 15 seconds, then use the memory. Read the logs of the container that crashed while its replacement is still running. If it crashes at once, those logs may already be gone.
- **With simulated workers:** run this pod on the control plane. Nothing really runs on the workers.
- **Afterwards:** delete the pod.

### 10. Push another pod out
- **Question:** fill a worker, then create a pod with a higher PriorityClass that only fits there. Who gets evicted, and where does it go?
- **Docs:** [Pod Priority and Preemption](https://kubernetes.io/docs/concepts/scheduling-eviction/pod-priority-preemption/)
- **Watch:** fill the worker with requests, not real load. Compare a bare pod with one that a Deployment owns.
- **Afterwards:** delete both pods, but keep the PriorityClass.

### 11. Add a NoExecute taint to worker 1
- **Question:** which pods leave, and does `log-agent` survive? Why?
- **Docs:** [Taint-based evictions](https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/#taint-based-evictions)
- **Watch:** where the evicted `web` pod ends up.
- **Afterwards:** remove the taint.

### 12. Add a LimitRange
- **Question:** set default requests and limits for `lab02`, then create a pod with no resources. Who changed your pod?
- **Docs:** [Limit Ranges](https://kubernetes.io/docs/concepts/policy/limit-range/), [Admission Control](https://kubernetes.io/docs/reference/access-authn-authz/admission-controllers/)
- **Watch:** compare your YAML with what the cluster stored. Do pods that already ran change too?

### 13. Stop the scheduler
- **Question:** move `kube-scheduler.yaml` out of `/etc/kubernetes/manifests` on the control plane (use SSH, or `minikube ssh`). What happens to running pods, and to new ones? Then get a new pod running anyway.
- **Docs:** [Static Pods](https://kubernetes.io/docs/tasks/configure-pod-container/static-pod/), [minikube ssh](https://minikube.sigs.k8s.io/docs/commands/ssh/), [nodeName](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#nodename)
- **Watch:** try deleting the scheduler's pod with `kubectl` first. What brings it back?
- **Afterwards:** move the file back. Keep it on the control plane, but not in `/tmp`, which may not survive a restart.

## Clean up

### 14. Leave no surprises
- **Goal:** the scheduler runs, no worker has a taint you did not plan, and nothing in `lab02` is stuck.
- **Why:** a forgotten taint or a missing scheduler looks like a new bug the next time you open the lab.

When you have finished the lab:
- **With minikube:** delete the cluster with `minikube delete -p lab02`. That removes everything in it, but not your files.
- **With your own cluster:** delete the `lab02` namespace and your PriorityClass. Remove the simulated workers, or the labels and taints you put on real ones.

## When something fails

Check in this order: **pod status, events, taints, requests, scheduler.**

- **Docs:** [Debug Pods](https://kubernetes.io/docs/tasks/debug/debug-application/debug-pods/), [Troubleshooting Clusters](https://kubernetes.io/docs/tasks/debug/debug-cluster/)
