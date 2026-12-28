# 03: Highly available database environment

Build an application backend that uses PostgreSQL and Redis.

Each step says what to reach, why it matters, and which docs to read. It does not give the solution.
Run `./check.py` at any point to see what is done and what is left.

**You need:** a cluster ([minikube](https://minikube.sigs.k8s.io/docs/start/) or [your own](../README.md#use-your-own-cluster)), [kubectl](https://kubernetes.io/docs/tasks/tools/) and Python 3.12 or newer.

Images: `postgres:17`, `redis:7-alpine`, `hashicorp/http-echo` (a placeholder backend)

> **Keep credentials out of git.** A Secret manifest is only base64-encoded, so anyone who can read it has the password. Put `secret` in the filename and this folder's `.gitignore` will skip it. Use a throwaway password.

## Build

### 1. Namespace
- **Goal:** a `lab03` namespace that holds everything in this lab.
- **Why:** it keeps the lab apart from your other work, and the last challenge needs a boundary to protect.
- **Docs:** [Namespaces](https://kubernetes.io/docs/concepts/overview/working-with-objects/namespaces/)

### 2. ConfigMap
- **Goal:** at least one ConfigMap that PostgreSQL, Redis or the backend uses.
- **Why:** the same image can run with different settings, without a rebuild.
- **Docs:** [ConfigMaps](https://kubernetes.io/docs/concepts/configuration/configmap/), [Configure a Pod to Use a ConfigMap](https://kubernetes.io/docs/tasks/configure-pod-container/configure-pod-configmap/)
- **Think about:** which settings belong here, and which belong in a Secret?

### 3. Secret
- **Goal:** PostgreSQL gets its password from a Secret, not from plain text in its manifest.
- **Why:** you can restrict who reads Secrets, and share your other manifests safely.
- **Docs:** [Secrets](https://kubernetes.io/docs/concepts/configuration/secret/), [Distribute Credentials Securely](https://kubernetes.io/docs/tasks/inject-data-application/distribute-credentials-secure/), [Good practices](https://kubernetes.io/docs/concepts/security/secrets-good-practices/)
- **Think about:** who can read a Secret in your cluster?

### 4. PostgreSQL
- **Goal:** a `postgres:17` StatefulSet that is ready and accepts connections.
- **Why:** a StatefulSet gives each pod a fixed name and its own storage. A Deployment does not.
- **Docs:** [StatefulSets](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/), [StatefulSet Basics](https://kubernetes.io/docs/tutorials/stateful-application/basic-stateful-set/), [postgres image](https://hub.docker.com/_/postgres)
- **Think about:** which environment variable does the image refuse to start without?

### 5. Persistent storage
- **Goal:** a bound PersistentVolumeClaim, mounted where PostgreSQL keeps its data.
- **Why:** a container's own files disappear with its pod.
- **Docs:** [Persistent Volumes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/), [Storage Classes](https://kubernetes.io/docs/concepts/storage/storage-classes/), [postgres image](https://hub.docker.com/_/postgres) (read the `PGDATA` section)
- **Think about:** what happens if you mount the volume one folder too high?

### 6. Redis
- **Goal:** a `redis:7-alpine` Deployment that is ready.
- **Why:** as a cache, Redis can lose its data, so it does not need a StatefulSet.
- **Docs:** [Deployments](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/), [redis image](https://hub.docker.com/_/redis)

### 7. Services
- **Goal:** one Service that reaches PostgreSQL and one that reaches Redis, each on the port the app listens on.
- **Why:** the backend needs names that stay the same when pods are replaced.
- **Docs:** [Service](https://kubernetes.io/docs/concepts/services-networking/service/), [Headless Services](https://kubernetes.io/docs/concepts/services-networking/service/#headless-services)
- **Think about:** what does a StatefulSet gain from a headless Service?

### 8. Backend
- **Goal:** a `hashicorp/http-echo` Deployment that is ready.
- **Why:** it holds the place of a real application. It does not talk to the databases itself.
- **Docs:** [Deployments](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/), [http-echo](https://github.com/hashicorp/http-echo)

### 9. Manifests
- **Goal:** everything lives in YAML files in this folder, and each resource names its namespace.
- **Why:** you can rebuild the lab from files, and nothing lands in the wrong namespace.

## Challenges

Predict the result before you try each one. The script checks 13 and 14, which leave something behind in the cluster. The others are for you to observe.

### 10. Delete the PostgreSQL pod
- **Question:** does the data survive? Create a table with a row first, so you can tell.
- **Docs:** [StatefulSets](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/)
- **Watch:** the new pod's name, and which claim it uses.

### 11. Delete the PVC
- **Question:** what happens, and when? This destroys the database, so use test data only.
- **Docs:** [Storage Object in Use Protection](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#storage-object-in-use-protection), [Reclaiming](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#reclaiming)
- **Watch:** the claim's status while the pod still runs, and then after the pod is gone.

### 12. Change the database credentials
- **Question:** is it enough to change the Secret and restart the pod?
- **Docs:** [postgres image](https://hub.docker.com/_/postgres) (when are the `POSTGRES_*` variables used?), [ALTER ROLE](https://www.postgresql.org/docs/17/sql-alterrole.html)
- **Watch:** test over the network, from another pod. Local connections inside the container may not ask for a password.

### 13. Schedule PostgreSQL onto a specific node
- **Question:** how does the scheduler choose, and what happens if no node matches?
- **Docs:** [Assigning Pods to Nodes](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/), [Assign Pods to Nodes](https://kubernetes.io/docs/tasks/configure-pod-container/assign-pods-nodes/), [minikube multi-node](https://minikube.sigs.k8s.io/docs/tutorials/multi_node/)
- **Watch:** with several nodes, where does the volume live? See [minikube persistent volumes](https://minikube.sigs.k8s.io/docs/handbook/persistent_volumes/).

### 14. Block access from other namespaces
- **Question:** how do you let in pods from `lab03` and nobody else?
- **Docs:** [Network Policies](https://kubernetes.io/docs/concepts/services-networking/network-policies/), [Declare Network Policy](https://kubernetes.io/docs/tasks/administer-cluster/declare-network-policy/), [minikube network policy](https://minikube.sigs.k8s.io/docs/handbook/network_policy/)
- **Watch:** the script reads the policy, but cannot tell whether your cluster enforces it. A default minikube does not. Test it from a pod in another namespace.

## Is this highly available?

Not yet. One PostgreSQL pod restarts by itself, but the database is down while it does. Raising `replicas` gives you separate, empty databases, not copies. Real high availability also needs replication and failover.

## When something fails

Check in this order: **pod status, events, logs, claim, endpoints.**

- **Docs:** [Debug Services](https://kubernetes.io/docs/tasks/debug/debug-application/debug-service/), [Debugging DNS](https://kubernetes.io/docs/tasks/administer-cluster/dns-debugging-resolution/)
