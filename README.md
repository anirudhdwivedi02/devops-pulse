# DevOps Pulse

A dependency-free Python HTTP service with a responsive operational dashboard. A learning project for OpenRiti / OpenChoreo v1.3.x. Application health is real; the tracked requests and recent events are local to each process, reset on restart, and are not cluster-wide telemetry. The intentional test 503 endpoint does not affect service health. No credentials are required for this disposable demo; do not expose it as a production service.

## Local test
```bash
docker build -t devops-pulse:v1 .
docker run --rm -d --name devops-pulse -p 127.0.0.1:8088:8080 devops-pulse:v1
```
Open http://localhost:8088/ and test the health, version, and simulated 503 buttons.
```bash
docker logs devops-pulse
docker stop devops-pulse
```

## Deploy from source in OpenRiti
1. Push these files to your own GitHub repository. A public demo repository is simplest for a disposable playground; do not include credentials or proprietary files.
2. Create a project named `devops-lab` in your allocated sandbox namespace.
3. Create a service or web application component named `devops-pulse`.
4. Choose Build from Source and the Dockerfile build workflow offered by your sandbox.
5. Set repository URL to your GitHub repo, branch `main`, application path `/` (or `.`), Docker context `/` (or `.`), and Dockerfile path `/Dockerfile` (or `./Dockerfile`).
6. Enable auto deployment to Development if available. Start a build and inspect its task logs. The workload descriptor declares an external HTTP endpoint on port 8080.
7. When ready, open the endpoint shown in the portal. UI labels and available workflow names can differ by release.

## Release exercise
Change the default APP_VERSION in app.py from 1.0.0 to 1.1.0, commit, push, rebuild, and compare the new deployment. Roll back using the previous ComponentRelease rather than modifying the running container.

## API
- GET / : dashboard
- GET /health : liveness response
- GET /version : application version
- GET /api/status : instance counters and events (not recorded as tracked requests)
- GET /api/simulate-error : intentional HTTP 503 for testing; the service remains healthy
