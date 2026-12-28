# Simulated workers

Run lab 02 on a single-node kubeadm cluster, with no extra machines.

[KWOK](https://kwok.sigs.k8s.io/) adds three workers that exist only in the Kubernetes API. The scheduler, taints, evictions and priorities are real. The containers on these workers are not: a pod there says `Running`, but nothing runs.

> **Only for lab 02.** In labs 01 and 03, pods on simulated workers would look healthy but never answer. [Remove the workers](#remove) before you start those labs.

## Before you start

- `kubectl get nodes` shows your node as `Ready`. If it says `NotReady`, check that you have installed a [network plugin](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/create-cluster-kubeadm/#pod-network).
- The control plane still has its `NoSchedule` taint. kubeadm adds it for you.

## Install

Run these from this folder. The order matters: anything that must really run has to be tied to your real node before the simulated workers exist.

1. Install KWOK and metrics-server:

   ```bash
   kubectl apply -f https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/kwok.yaml
   kubectl apply -f https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/stage-fast.yaml
   kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.9.2/components.yaml
   ```

2. Let metrics-server accept the kubelet's self-signed certificate. This turns off a security check, so use it only in a lab:

   ```bash
   kubectl -n kube-system patch deployment metrics-server --type=json \
     -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
   ```

3. Keep the system pods on the real node, and wait for them:

   ```bash
   for name in coredns kwok-controller metrics-server; do
     kubectl -n kube-system patch deployment "$name" --patch-file pin-to-control-plane.yaml
     kubectl -n kube-system rollout status deployment "$name" --timeout=3m
   done
   ```

   Do the same for any other Deployment your cluster depends on, such as your network plugin's controller.

4. Add the workers:

   ```bash
   kubectl apply -f nodes.yaml
   kubectl get nodes
   ```

You should see your control plane, `worker-1`, `worker-2` and `worker-3`, all `Ready`.

## What is different in lab 02

- **Logs and exec:** `kubectl logs` and `kubectl exec` do not work for pods on simulated workers.
- **Metrics:** `kubectl top` only has data for your real node and the pods on it.
- **Step 9, memory:** a simulated container never uses memory. Send this pod to the control plane, with a `nodeSelector` and a toleration.
- **Step 10, priority:** each simulated worker has 2 CPUs and 2 GiB of memory to fill.

## Remove

```bash
kubectl delete -f nodes.yaml
```

Kubernetes then cleans up the pods that were on them, which can take a minute.
