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

### [02: Highly available database environment](02_highly_available_database)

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

You need [minikube](https://minikube.sigs.k8s.io/docs/start/), [kubectl](https://kubernetes.io/docs/tasks/tools/) and Python 3.12 or newer.
