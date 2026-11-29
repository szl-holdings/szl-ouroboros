---
license: apache-2.0
tags:
  - szl-holdings
  - governance
  - ouroboros
  - loop-tax
  - muyu
  - ayllu-nawpa-yachay
  - provenance
  - doi:10.5281/zenodo.24240166
---

<p><img src="https://raw.githubusercontent.com/szl-holdings/szl-brand/27d12e77fc0f9f1a0e5fae8b34adf2380d51d070/kit/logos/orbit-v2/suite/szl-icon-32.svg" alt="SZL Holdings" width="40" height="40" /></p>


# {{KERNEL_NAME}} has moved to the kernel repository


House name: **Muyu**. Shared graph: **Ayllu Ñawpa Yachay**.

Cite the [szl-ouroboros software archive](https://doi.org/10.5281/zenodo.24240166) for this package. The [Ouroboros thesis](https://doi.org/10.5281/zenodo.19944926) documents the related research.

Python backend source: [`szl-holdings/szl-ouroboros`](https://github.com/szl-holdings/szl-ouroboros).
Frontend and agentic-loop product source: [`szl-holdings/platform`](https://github.com/szl-holdings/platform), package `@workspace/ouroboros-loop`. The archived repository `szl-holdings/ouroboros` is not the source. There is no Hugging Face Space for this kernel.

This model repository holds no loadable build and no weights. The `kernels` library
(0.16 and later) loads kernels only from the kernel repository:

**[{{KERNEL_URL}}]({{KERNEL_URL}})**

```python
# pip install "kernels>=0.17.2" torch
from kernels import get_kernel

ouroboros = get_kernel("{{REPO_ID}}", version={{KERNEL_VERSION}}, trust_remote_code=True)
```

The source of truth is [{{GITHUB_REPOSITORY}}](https://github.com/{{GITHUB_REPOSITORY}}).
Its `hf-kernel-publish` workflow builds the kernel, verifies it through `get_kernel`, and
then updates this pointer. Commits of this model repository are not kernel revisions.
The provenance, audit and BOM records kept here describe earlier publications.

Artwork: SZL Orbit · © 2026 SZL Holdings / Stephen Lutar · [CC BY 4.0](https://github.com/szl-holdings/szl-brand/blob/27d12e77fc0f9f1a0e5fae8b34adf2380d51d070/kit/LICENSE) · [Trademark notice](https://github.com/szl-holdings/szl-brand/blob/27d12e77fc0f9f1a0e5fae8b34adf2380d51d070/NOTICE).
