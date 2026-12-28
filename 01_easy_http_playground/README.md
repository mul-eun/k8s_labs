# Kubernetes HTTP playground: guide

Each step says what to reach, why it matters, and which docs to read. It does not give the solution.
Run `./check.py` at any point to see what is done and what is left.

**You need:** a cluster ([minikube](https://minikube.sigs.k8s.io/docs/start/) or [your own](../README.md#use-your-own-cluster)), [kubectl](https://kubernetes.io/docs/tasks/tools/) and Python 3.12 or newer.

**Stuck?** One working answer is in [`solution/`](solution). Try the docs first.

Images: `nginx:alpine`, `hashicorp/http-echo`, `curlimages/curl`

## Build

### 1. Namespaces
- **Goal:** separate `frontend` and `backend` namespaces.
- **Why:** they keep names, permissions and policies apart. They do not block traffic.
- **Docs:** [Namespaces](https://kubernetes.io/docs/concepts/overview/working-with-objects/namespaces/)
- **Think about:** where does a resource go if its YAML has no `namespace:`?

### 2. Frontend
- **Goal:** an `nginx:alpine` Deployment with 2 replicas in `frontend`.
- **Why:** a Deployment keeps the number of pods you asked for and handles updates.
- **Docs:** [Deployments](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/), [Images](https://kubernetes.io/docs/concepts/containers/images/), [nginx image](https://hub.docker.com/_/nginx)

### 3. Backend API
- **Goal:** a `hashicorp/http-echo` Deployment with 3 replicas in `backend`.
- **Why:** several replicas let the API survive losing a pod.
- **Docs:** [Deployments](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/), [http-echo](https://github.com/hashicorp/http-echo)
- **Think about:** which port does the app listen on, and who decides that?

### 4. ClusterIP Service
- **Goal:** one Service in `backend` that reaches every API pod.
- **Why:** pod IPs change. A Service gives callers one stable name.
- **Docs:** [Defining a Service](https://kubernetes.io/docs/concepts/services-networking/service/#defining-a-service), [Labels and selectors](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/), [EndpointSlices](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)
- **Think about:** what is the difference between `port` and `targetPort`?

### 5. Curl pod
- **Goal:** a `curlimages/curl` pod in `frontend` that gets a reply from the API, using its DNS name.
- **Why:** it tests the path a real frontend would use.
- **Docs:** [Get a shell to a container](https://kubernetes.io/docs/tasks/debug/debug-application/get-shell-running-container/), [curl image](https://hub.docker.com/r/curlimages/curl), [DNS for Services and Pods](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)
- **Think about:** why does the short Service name fail from another namespace?

## Clean up

### 6. Leave no surprises
- **Goal:** no Services without endpoints, and a `namespace:` in every manifest.
- **Why:** without it, `kubectl apply` uses your current context's namespace, which may be the wrong one.
- **Docs:** [Namespaces](https://kubernetes.io/docs/concepts/overview/working-with-objects/namespaces/), [kubectl quick reference](https://kubernetes.io/docs/reference/kubectl/quick-reference/)

## When something fails

Check in this order: **DNS, endpoints, port, namespace.**

- **Docs:** [Debug Services](https://kubernetes.io/docs/tasks/debug/debug-application/debug-service/), [Debugging DNS](https://kubernetes.io/docs/tasks/administer-cluster/dns-debugging-resolution/), [curl exit codes](https://everything.curl.dev/cmdline/exitcode.html)
