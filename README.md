# Kubernetes labs

Small, hands-on labs for learning Kubernetes on a local cluster. Each lab says what to build and why, links to the official docs, and has a script that checks your progress.

## Labs

### [01: Easy HTTP playground](01_easy_http_playground)

Run an nginx frontend and a small HTTP API in separate namespaces, then reach the API from the frontend's namespace by its DNS name.

**What it teaches**

- **Namespaces:** how they separate resources, and what happens when a manifest does not name one
- **Deployments:** how to keep several replicas of an app running
- **Services:** how a ClusterIP Service gives changing pods one stable address
- **Labels and selectors:** how a Service finds its pods, and why it can end up with no endpoints
- **Ports:** the difference between `port`, `targetPort` and the port the app listens on
- **DNS:** how to call a Service from another namespace
- **Debugging:** how to tell a DNS problem from a port problem using curl's errors

### [02: Who runs where?](02_who_runs_where)

Place pods on a 4-node cluster, then break nodes, limits and the scheduler to see what the cluster repairs by itself.

**What it teaches**

- **Taints, tolerations and affinity:** how nodes refuse pods, and how pods choose nodes
- **DaemonSets:** how to run one pod on every node
- **Requests and limits:** what the scheduler counts, and what happens when a container uses too much memory
- **Priority:** who has to leave when a node is full
- **Admission control:** how a LimitRange changes pods as they are created
- **Static pods:** how the control plane runs, and what still works without a scheduler

### [03: Highly available database environment](03_highly_available_database)

Run PostgreSQL and Redis behind a placeholder backend, then find out what happens to the data when pods and volumes go away.

**What it teaches**

- **StatefulSets:** why a database needs a fixed name and its own storage
- **Storage:** how claims and volumes work, and what survives when you delete each one
- **ConfigMaps and Secrets:** how to keep settings and credentials out of the image
- **Scheduling:** how to place a pod on a specific node
- **Network policies:** how to keep other namespaces away from the database

## How to use a lab

1. Open the lab's folder and follow its `README.md`.
2. Run `./check.py` in that folder to see what is done and what is left.
3. If you get stuck, compare your work with `solution/`, if the lab has one yet.

You need a cluster, [kubectl](https://kubernetes.io/docs/tasks/tools/) and Python 3.12 or newer. The labs use [minikube](https://minikube.sigs.k8s.io/docs/start/) by default. With minikube, lab 02 also needs [Docker](https://docs.docker.com/get-started/get-docker/).

## Use your own cluster

The labs also work on a [kubeadm](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/create-cluster-kubeadm/) cluster, even with a single node. Use one you can afford to break.

- **Cluster name:** the scripts refuse to check a cluster they do not expect, so tell them its name. kubeadm calls it `kubernetes` by default: `CLUSTER=kubernetes ./check.py`.
- **Labs 01 and 03 on a single node:** [let pods run on the control plane](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/create-cluster-kubeadm/#control-plane-node-isolation).
- **Lab 02:** needs one control plane and three workers. With a single node, add [simulated workers](simulated-workers).
- **Lab 03:** kubeadm does not include storage. Install a provisioner, such as [local-path-provisioner](https://github.com/rancher/local-path-provisioner), or create the PersistentVolume yourself. Network policies need a network plugin that enforces them, such as Calico.
