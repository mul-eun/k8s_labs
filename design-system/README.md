# Kubernetes diagram design system

Shapes and rules for drawing the labs in [draw.io](https://www.drawio.com/), so every diagram reads the same way.

- **`k8s-library.xml`**: the shapes, ready to drag into a diagram
- **`k8s-design-system.drawio`**: a reference sheet that shows every shape and colour

## Use it

1. In draw.io, choose **File > Open Library** and pick `k8s-library.xml`. The shapes appear in the left panel.
2. Drag in a cluster, then namespaces, then workloads, then pods.
3. Double-click a shape to change its name, label or port.

[Lab 01's diagram](../01_easy_http_playground/diagram/) is a full example.

## Rules

- **Colour shows what a thing does**, not which app it belongs to: blue runs code, orange is network, purple is config, teal is storage.
- **Use real names** from the manifests, with the kind above them.
- **Labels use the tag icon.** A solid tag is a label on a pod. A dashed tag is the selector that looks for it.
- **Ports are red tabs** on the edge that receives traffic. Put `port` on the Service, and the port the app listens on on the pod.
- **Arrows follow the request.** Do not draw replies.
- **Dashed means possible**, such as pods that exist only after scaling up. Namespace borders and selectors are also dashed.
- **Never put a real Secret value in a diagram.** Show only the Secret's name.
