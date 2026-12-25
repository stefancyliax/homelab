# GPU Worker

`gpu-worker` is a physical NixOS node for AI inference. It has an Nvidia RTX 5060 Ti with 16 GB. It is off when it is not necessary. For its deployment, see [deployment.md](deployment.md).

## Drivers

`nodes/gpu-worker/configuration.nix` contains the Nvidia driver and the container toolkit. The toolkit gives containers access to the GPU. This GPU must have `hardware.nvidia.open = true`. To do a test, run `nvidia-smi`.

## llama-swap

[llama-swap](https://github.com/mostlygeek/llama-swap) is a NixOS service. It starts and stops [llama.cpp](https://github.com/ggerganov/llama.cpp) models on demand. Its API is compatible with OpenAI.

- The address is `http://100.90.253.20:8080`, on Tailscale only.
- `modules/llama-swap.nix` contains the models, their aliases and their parameters.
- A model stops after 300 seconds without a request.
- The models in the group `paperless` do not stop each other.

Paperless-GPT and [Hindsight](ai-agents.md#hindsight) use this API.

### Models

Each file is on Hugging Face. The model files are in `/var/lib/models/`.

| Model | Use | Repository | File → local name |
|---|---|---|---|
| `qwen3-vl-8b` | Text and images | `unsloth/Qwen3-VL-8B-Instruct-GGUF` | `Qwen3-VL-8B-Instruct-Q4_K_M.gguf` |
| | | `Qwen/Qwen3-VL-8B-Instruct-GGUF` | `mmproj-Qwen3VL-8B-Instruct-F16.gguf` |
| `qwen3.5-9b`, `qwen3.5-9b-hermes` | Chat. The second has a context of 120,000 tokens | `unsloth/Qwen3.5-9B-GGUF` | `Qwen3.5-9B-UD-Q4_K_XL.gguf` |
| `qwen3.6-35b` | Hindsight. Must have 32 GB of system RAM | `unsloth/Qwen3.6-35B-A3B-GGUF` | `Qwen3.6-35B-A3B-UD-Q4_K_M.gguf` |
| | | | `mmproj-BF16.gguf` → `mmproj-Qwen3.6-35B-A3B-BF16.gguf` |
| `glm-ocr`, `glm-ocr-cpu` | OCR. The second uses only the CPU | `ggml-org/GLM-OCR-GGUF` | `GLM-OCR-f16.gguf` |
| | | | `mmproj-GLM-OCR-Q8_0.gguf` |
| `gemma4-e4b` | Fast tags for documents | `unsloth/gemma-4-E4B-it-GGUF` | `gemma-4-E4B-it-Q4_K_M.gguf` |
| | | | `mmproj-F16.gguf` → `mmproj-gemma-4-E4B-F16.gguf` |
| `gemma4-12b` | Text | `unsloth/gemma-4-12b-it-GGUF` | `gemma-4-12b-it-UD-Q4_K_XL.gguf` |
| `gemma4-12b-qat` | Text and images | `unsloth/gemma-4-12B-it-qat-GGUF` | `gemma-4-12B-it-qat-UD-Q4_K_XL.gguf` |
| | | | `mmproj-F16.gguf` → `mmproj-gemma-4-12B-it-qat-F16.gguf` |
| `gemma4-26b-qat` | Text and images | `unsloth/gemma-4-26B-A4B-it-qat-GGUF` | `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` |
| | | | `mmproj-F16.gguf` → `mmproj-gemma-4-26B-A4B-it-qat-F16.gguf` |
| `mineru` | Document structure | `mradermacher/MinerU2.5-Pro-2604-1.2B-GGUF` | `MinerU2.5-Pro-2604-1.2B.f16.gguf` |
| | | | `MinerU2.5-Pro-2604-1.2B.mmproj-f16.gguf` |
| `minicpm-v` | OCR | `openbmb/MiniCPM-V-2_6-gguf` | `ggml-model-Q4_K_M.gguf` → `minicpm-v-2.6-Q4_K_M.gguf` |
| | | | `mmproj-model-f16.gguf` → `minicpm-v-2.6-mmproj-f16.gguf` |
| `minicpm-v-4.5` | OCR | `openbmb/MiniCPM-V-4_5-gguf` | `ggml-model-Q4_K_M.gguf` → `minicpm-v-4.5-Q4_K_M.gguf` |
| | | | `mmproj-model-f16.gguf` → `minicpm-v-4.5-mmproj-f16.gguf` |
| `nemotron-nano` | OCR | `Vastined/NVIDIA-Nemotron-Nano-12B-v2-VL-BF16-GGUF` | `NVIDIA-Nemotron-Nano-12B-v2-VL-Q5_K_M.gguf` |
| | | | `NVIDIA-Nemotron-Nano-12B-v2-VL-BF16-mmproj.gguf` |

### Add a Model

1. Download the file on `gpu-worker`:
   ```bash
   sudo mkdir -p /var/lib/models
   sudo wget -O /var/lib/models/<local-name> "https://huggingface.co/<repository>/resolve/main/<file>"
   ```
2. Add the model to `settings.models` in `modules/llama-swap.nix`.
3. Add the model to the table above.
4. Push the change to `main`.

## Wake-on-LAN

`gpu-worker` starts when it receives a magic packet. You can send the packet in two ways:

- **Home Assistant:** Use the switch of the `wake_on_lan` integration.
- **`infra-node`:** Run `wakeonlan a8:a1:59:f0:be:6a`.

A NetworkManager profile for the interface `enp7s0` enables this function. NetworkManager ignores a udev rule. In the BIOS, "Wake on LAN" or "Power On By PCI-E" must be on.
