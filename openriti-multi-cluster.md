# Integrating a Second Kubernetes Cluster into OpenRiti

This guide explains how we connected an **additional cluster** (`cafe-dp`) to an existing
OpenRiti installation (`openchoreo-quick-start`) so that a second project could deploy to a
**different cluster** instead of the default one.

It also covers how feasible this is in general and how the same idea maps onto production
clusters such as EKS.

---

## 1. The mental model

OpenRiti separates **where you manage** from **where workloads run**:

| Plane | Role | Runs on |
|-------|------|---------|
| Control Plane | API, portal (Backstage UI), CLI backend, controllers, identity | The original cluster |
| Data Plane | Runs your application pods and routes traffic | The original cluster, **and any additional cluster you register** |
| Workflow Plane | Builds images from source (Argo Workflows) | Usually the original cluster |
| Observability Plane | Logs/metrics/traces | Usually the original cluster |

Key point: **the UI is not duplicated.** The portal, API and `occ` CLI all live on the Control
Plane. When you add a cluster, you are only adding another **Data Plane** target. Users keep the
same URL and the same logins; deployments simply land in a different cluster.

Clusters connect with an **outbound WebSocket + mTLS** link:

```text
ctrl cluster                          remote cluster
┌───────────────────────┐             ┌───────────────────────┐
│  Cluster Gateway :8443 │─── wss ────│  cluster-agent        │
│  (control plane)       │   mTLS      │  (data plane)         │
└───────────────────────┘             └───────────────────────┘
  only this side needs                    connects OUT, no
  to be reachable                         inbound ports needed
```

Only the Control Plane's **external** Cluster Gateway must be reachable from the other cluster.
The remote data plane dials out; you never open inbound ports on it.

Two Services back the gateway on the control plane:

- `cluster-gateway` (ClusterIP) — internal only; also carries the private `:8444` API used by
  planes in the **same** cluster.
- `cluster-gateway-external` (ClusterIP by default) — the agent-facing `:8443` WebSocket listener.
  **This is the one you expose** for remote clusters.

---

## 2. How deployment targeting works

An **Environment** (`development`, `staging`, `production`) references a **DataPlane**:

```yaml
apiVersion: openchoreo.dev/v1alpha1
kind: Environment
metadata:
  name: development
  namespace: <namespace>
spec:
  dataPlaneRef:
    kind: ClusterDataPlane      # or DataPlane (namespace-scoped)
    name: cafe-dp
  isProduction: false
```

So "use another cluster for my project" really means:

1. Register the other cluster as a `ClusterDataPlane` (or a namespace-scoped `DataPlane`).
2. Point that project's Environment(s) `dataPlaneRef` at it.

`dataPlaneRef` is **immutable** — to change it you delete and recreate the Environment.

### Per-environment vs per-project

- **Per environment:** one `ClusterDataPlane` per cluster; each Environment points at its own.
  (dev → cluster A, staging → cluster B, prod → cluster C).
- **Per project:** a namespace-scoped `DataPlane` inside the project's namespace. Isolated to that
  namespace; cluster-wide `ClusterDataPlane`s remain visible everywhere.

For our case we used a **separate namespace** on the existing control plane, bound to `cafe-dp`,
so the original `default` namespace and its apps were left untouched.

---

## 3. Prerequisites

### On the control plane cluster
- OpenRiti Control Plane installed (already the case).
- The Cluster Gateway certificate SANs must include whatever address remote agents use to reach it.
- A way to expose `cluster-gateway-external` (LoadBalancer, NodePort, or TLS passthrough).

### On the new cluster
- **Kubernetes 1.34+** (OpenRiti minimum). A cluster on an older k3s image will fail.
- Gateway API CRDs, cert-manager, External Secrets Operator, kgateway.
- A default StorageClass.
- Network reachability to the control plane's Cluster Gateway.

### Host-level gotcha (this bit us locally)
Running **two k3d clusters on one Docker host** exhausted the kernel inotify limit. The second
cluster's containerd failed with:

```text
failed to create CRI service: failed to create cni conf monitor ... too many open files
```

Fix on the Docker host (needs root):

```bash
sudo sysctl -w fs.inotify.max_user_instances=1024
sudo sysctl -w fs.inotify.max_user_watches=524288
echo -e "fs.inotify.max_user_instances=1024\nfs.inotify.max_user_watches=524288" | sudo tee /etc/sysctl.d/99-inotify.conf
```

Then restart the node so containerd picks it up.

---

## 4. Full step-by-step (local k3d example)

All commands run on the Docker **host**, not inside the quick-start container. The two clusters
end up on separate Docker networks; we bridge them so the remote agent can reach the gateway.

### Step 0 — Create the second cluster (matching image!)

k3d's default image is old and lacks a working CRI on many kernels; use the same k3s image as the
working cluster and make sure k8s is 1.34+:

```bash
k3d cluster create cafe-dp \
  --image rancher/k3s:v1.37.2-k3s1 \
  --servers 1 --agents 0 \
  --api-port 0.0.0.0:6551 \
  -p "19081:19080@servers:0:proxy" \
  -p "19444:19443@servers:0:proxy" \
  --kubeconfig-switch-context=false --wait
```

Verify: `kubectl --context k3d-cafe-dp get nodes` → must be `Ready`.

### Step 1 — Bridge the Docker networks

```bash
docker network connect k3d-openchoreo-quick-start k3d-cafe-dp-server-0
```

Now `cafe-dp` containers share a network with the control-plane cluster and can resolve/reach it.

### Step 2 — Make the control-plane gateway reachable

Expose `cluster-gateway-external` (pick one):

- **NodePort** (simplest for k3d): patch the service to `NodePort` and note the node port, then map
  it on the k3d load balancer.
- **LoadBalancer**: `kubectl patch svc cluster-gateway-external -n openchoreo-control-plane -p '{"spec":{"type":"LoadBalancer"}}'`.
- **Cert SAN:** ensure the address used by the agent is in the gateway cert. Add the DNS/IP SAN:

```bash
kubectl patch certificate cluster-gateway-tls -n openchoreo-control-plane \
  --type merge -p '{"spec":{"ipAddresses":["<GATEWAY_IP>"]}}'
kubectl delete secret cluster-gateway-tls -n openchoreo-control-plane
kubectl rollout restart deployment/cluster-gateway -n openchoreo-control-plane
```

  (k3d export ports are commonly reachable at the host gateway, e.g. `172.x.0.1`.)

### Step 3 — Extract the control-plane CA

```bash
CP_CA=$(kubectl --context k3d-openchoreo-quick-start get secret cluster-gateway-ca \
  -n openchoreo-control-plane -o jsonpath='{.data.ca\.crt}' | base64 -d)
echo "$CP_CA" > server-ca.crt
```

Extract from the **Secret**, not the ConfigMap.

### Step 4 — Install prerequisites on `cafe-dp`

```bash
kubectl --context k3d-cafe-dp apply --server-side \
  -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.5.1/standard-install.yaml
helm --kube-context k3d-cafe-dp upgrade --install cert-manager \
  oci://quay.io/jetstack/charts/cert-manager -n cert-manager --create-namespace \
  --version v1.19.4 --set crds.enabled=true --wait
helm --kube-context k3d-cafe-dp upgrade --install external-secrets \
  oci://ghcr.io/external-secrets/charts/external-secrets -n external-secrets \
  --create-namespace --version 2.0.1 --set installCRDs=true --wait
# kgateway CRDs + controller — REQUIRED. Without these the data-plane chart fails with
#   no matches for kind "HTTPListenerPolicy" in version "gateway.kgateway.dev/v1alpha1"
helm --kube-context k3d-cafe-dp upgrade --install kgateway-crds \
  oci://cr.kgateway.dev/kgateway-dev/charts/kgateway-crds \
  --create-namespace --namespace openchoreo-control-plane --version v2.3.11 --wait
helm --kube-context k3d-cafe-dp upgrade --install kgateway \
  oci://cr.kgateway.dev/kgateway-dev/charts/kgateway \
  --namespace openchoreo-control-plane --create-namespace --version v2.3.11 --wait
```

### Step 5 — Install the Data Plane on `cafe-dp`

Note on TLS: `gateway.tls.enabled=true` requires `gateway.tls.certificateRefs`, and the default
hostname placeholder is rejected. For the simplest local install, disable the data-plane gateway
TLS and expose HTTP only (`gateway.tls.enabled=false`, as used here).

```bash
kubectl --context k3d-cafe-dp create ns openchoreo-data-plane
kubectl --context k3d-cafe-dp create configmap cluster-gateway-ca \
  --from-file=ca.crt=./server-ca.crt -n openchoreo-data-plane
helm --kube-context k3d-cafe-dp upgrade --install openchoreo-data-plane \
  oci://cr.openchoreo.dev/openchoreo/helm-charts/openchoreo-data-plane \
  -n openchoreo-data-plane \
  --set clusterAgent.tls.enabled=true \
  --set clusterAgent.tls.generateCerts=true \
  --set clusterAgent.tls.serverCAConfigMap=cluster-gateway-ca \
  --set clusterAgent.tls.caSecretName="" \
  --set clusterAgent.serverUrl="wss://<CP-GATEWAY-HOST>:8443/ws" \
  --set gateway.httpPort=19080 --set gateway.httpsPort=19443
```

### Step 6 — Register the Data Plane on the control plane

```bash
AGENT_CA=$(kubectl --context k3d-cafe-dp get secret cluster-agent-tls \
  -n openchoreo-data-plane -o jsonpath='{.data.ca\.crt}' | base64 -d)
kubectl --context k3d-openchoreo-quick-start apply -f - <<EOF
apiVersion: openchoreo.dev/v1alpha1
kind: ClusterDataPlane
metadata:
  name: cafe-dp
spec:
  planeID: cafe-dp
  clusterAgent:
    clientCA:
      value: |
$(echo "$AGENT_CA" | sed 's/^/        /')
  gateway:
    ingress:
      external:
        name: gateway-default
        namespace: openchoreo-data-plane
        http:
          host: openchoreoapis.localhost
          listenerName: http
          port: 19080
  secretStoreRef:
    name: default
EOF
```

Verify the agent connected:

```bash
kubectl --context k3d-openchoreo-quick-start get clusterdataplane cafe-dp \
  -o jsonpath='{.status.agentConnection}'
```

### Step 7 — Use it for another project

Create a namespace for the new project and point an Environment at `cafe-dp`:

```bash
kubectl --context k3d-openchoreo-quick-start create namespace team-b
kubectl --context k3d-openchoreo-quick-start label namespace team-b openchoreo.dev/control-plane=true
```

```yaml
apiVersion: openchoreo.dev/v1alpha1
kind: Environment
metadata:
  name: development
  namespace: team-b
spec:
  dataPlaneRef:
    kind: ClusterDataPlane
    name: cafe-dp
  isProduction: false
```

Then create the Project/Component in namespace `team-b` as usual. Deployments for that project's
`development` environment land on `cafe-dp`, while the original `default` namespace keeps running
on the original Data Plane.

---

## 5. Production mapping (EKS)

The same five moving parts apply; only the plumbing changes:

1. Create the EKS cluster, install Gateway API CRDs, cert-manager, External Secrets, kgateway.
2. Add `eks-pod-identity-agent` (needed later for Crossplane/AWS resources).
3. Expose the control-plane `cluster-gateway-external` with a real LoadBalancer and add its DNS
   name to the gateway certificate SANs.
4. Extract the CP CA; install `openchoreo-data-plane` on EKS with
   `clusterAgent.serverUrl=wss://<gateway-dns>:8443/ws`.
5. Register a `ClusterDataPlane` (or `DataPlane`) with the EKS agent's client CA and gateway host.

For AWS-managed resources (RDS, ElastiCache) you additionally install Crossplane on the EKS data
plane and create IAM roles via EKS Pod Identity (see the Crossplane provisioner module).

---

## 6. How feasible is this?

- **Conceptually easy.** It is a first-class, documented OpenRiti capability
  (see "Multi-Cluster Connectivity"). You are adding a Data Plane, not a second platform.
- **Prerequisite hygiene is the real work:** a supported Kubernetes version, the four
  cluster add-ons, gateway exposure, and correct mTLS certificate exchange.
- **Local k3d caveat:** two clusters on one Docker host compete for kernel inotify/file limits.
  Raising `fs.inotify.max_user_instances` resolves it. Each extra cluster also consumes real
  RAM/CPU.
- **Effort estimate:** for an experienced engineer on managed Kubernetes (EKS/GKE), adding a data
  plane is roughly a few hours, dominated by DNS/TLS/LoadBalancer and IAM. Crossplane-backed AWS
  resources add meaningfully more (IAM, VPC/subnets, security groups).

### Gotchas we hit
1. k3d's default k3s image was too old (k8s 1.31) **and** its CRI failed to start; always pin the
   image and confirm `kubectl get nodes` is `Ready`.
2. `cluster-gateway-external` is `ClusterIP` by default — you must expose it for remote clusters.
3. The gateway cert only lists internal DNS by default — add the remote-facing SAN.
4. Two local clusters need a higher inotify limit.
5. `dataPlaneRef` is immutable — recreate the Environment to move it.

---

## 7. Current status in this project (DONE — working)

This integration was carried out and verified end to end on this machine.

- Control Plane + portal + CLI: **working** on the original `openchoreo-quick-start` cluster.
- Second cluster `cafe-dp`: **Ready** (k3s v1.37.2) after raising the host inotify limit.
- OpenRiti Data Plane installed on `cafe-dp`; its cluster-agent **connected** to the control
  plane (`connected: true, 1 agent connected`).
- Registered as `ClusterDataPlane/cafe-dp`.
- New namespace `team-b` with `Environment/development → ClusterDataPlane/cafe-dp`.
- Project `project-b` + component `react-starter-b` deployed there. Proof:

```text
$ kubectl --kubeconfig ~/.config/k3d/kubeconfig-cafe-dp.yaml get pods -n dp-team-b-project-b-development-58501776
NAME                                                   READY   STATUS    NODE
react-starter-b-development-708d633c-c7c9f4554-nrcz9   1/1     Running   k3d-cafe-dp-server-0
$ curl -s -o /dev/null -w "HTTP %{http_code}\n" \
    http://http-react-starter-development-team-b-46196de6.openchoreoapis.localhost:19081/
HTTP 200
```

The original `default` namespace and its apps were **left untouched** and still run on the
original cluster. The same UI/portal/CLI drives both.

### Exact values used on this machine

| Item | Value |
|------|-------|
| Control-plane kubeconfig | `~/.config/k3d/kubeconfig-openchoreo-quick-start.yaml` |
| cafe-dp kubeconfig | `~/.config/k3d/kubeconfig-cafe-dp.yaml` |
| Control-plane gateway NodePort | `31974` on control-plane node IP `172.25.0.2` |
| Agent `serverUrl` | `wss://172.25.0.2:31974/ws` |
| cafe-dp gateway ports | http `19081` → `19080`, https `19444` → `19443` (via load balancer) |
| Data-plane namespace on cafe-dp | `openchoreo-data-plane` |
| App namespace on cafe-dp | `dp-team-b-project-b-development-58501776` |

### Two things that needed a little extra work

1. **Namespace pre-creation lag.** The control-plane controller normally creates the
   `dp-<ns>-<project>-<env>-<hash>` namespace on the data plane before applying resources. In this
   environment it did not do so within the reconcile window and the apply failed with
   `namespaces "... not found"`. Creating that namespace manually on `cafe-dp` resolved it and the
   release then applied cleanly. In a healthy install this is automatic; if you see the same
   error, pre-create the data-plane namespace.

2. **Cert rotation after changing the planeID.** The cluster-agent generates its client CA/cert
   locally. If you change `clusterAgent.planeID` after install, the cert is re-issued and the
   `clientCA` you registered earlier is stale. Re-extract the agent CA and re-apply the
   `ClusterDataPlane` (or disconnect/reconnect) after such a change.

### Quick re-verification commands

```bash
KCCP=~/.config/k3d/kubeconfig-openchoreo-quick-start.yaml
KC=~/.config/k3d/kubeconfig-cafe-dp.yaml
# Plane is connected
kubectl --kubeconfig $KCCP get clusterdataplane cafe-dp -o jsonpath='{.status.agentConnection}'; echo
# Environment points at cafe-dp
kubectl --kubeconfig $KCCP get environment development -n team-b -o jsonpath='{.spec.dataPlaneRef}'; echo
# App runs on the second cluster
kubectl --kubeconfig $KC get pods -A | grep dp-team-b
```
