# Runtime evidence observatory — synthetic fixture
Muyu read-only projection and an isolated example frontend. This is a research demonstration, not a running host monitor. No host access, network connector, workload mutation, credential, evaluator authority or promotion.

From the repository root, use the existing Python package checkout:
```
PYTHONPATH=torch-ext python -m unittest discover -s tests -p test_runtime_observatory.py -v
PYTHONPATH=torch-ext python examples/runtime_observatory/serve.py
```
Open http://127.0.0.1:8000 locally; stop the server with Ctrl-C. The server responds only to the HTML and synthetic read-only JSON GET requests. Each node maps to one row and the same backend receipt digest. A digest is not a proof or a measurement.

Source integration: the pure module is `szl_ouroboros.runtime_observatory` (not the loop execution kernel); the HTML and local server are deliberately outside the installed module. Preserve the original bounded Muyu review/receipt and deployment boundaries. Existing `@workspace/ouroboros-loop` product integration and formal cross-language tests remain separate follow-up reviews. No expansion of permissions or deployment.

Inspiration: [Ouro Linux](https://github.com/haelan-ai/ouro-linux) program versus composition identity; [Kubernetes controllers](https://kubernetes.io/docs/concepts/architecture/controller/) observed versus desired state; [DCGM](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html) resource telemetry is not admission. Independently written; no proprietary operator or borrowed source.
