# NVIDIA CUDA Libraries (libs_cuda)

本项目后续目标为 **CUDA 12.x** 和 **cuDNN 9.x**（与较新的 `onnxruntime-gpu` 匹配）。

如果你发现当前目录仍放置的是 **CUDA 11.x** 和 **cuDNN 8.x** 的 DLL，则在安装了较新的 `onnxruntime-gpu` 时会出现版本不匹配问题。

## ⚠️ 遇到 "Require cuDNN 9.* and CUDA 12.*" 错误？

如果您在启动时看到如下错误日志，说明您的 `onnxruntime-gpu` 版本较高（通常为 1.17 或更新），而 `libs_cuda/` 的 DLL 版本偏旧，需要更新 DLL：

> Failed to create CUDAExecutionProvider. Require cuDNN 9.* and CUDA 12.*

### 解决方案

#### 方案 A：更新本地 DLL（推荐）
请下载 **CUDA Toolkit 12.x** 和 **cuDNN 9.x** 的 Windows ZIP 包，提取以下文件覆盖到当前目录：
1. `cudart64_12.dll`
2. `cublas64_12.dll`
3. `cublasLt64_12.dll`
4. `cudnn_adv_infer64_9.dll`
5. `cudnn_cnn_infer64_9.dll`
6. `cudnn_engines_precompiled.dll`
7. `cudnn_graph64_9.dll`
8. `cudnn_ops_infer64_9.dll`
9. `cudnn64_9.dll` (如果存在)

#### 方案 B：降级 Python 库（仅临时兜底）
如果您不想手动下载 DLL，可以使用 pip 降级 `onnxruntime-gpu` 以匹配当前的 CUDA 11 文件：

```powershell
pip install "onnxruntime-gpu<1.17"
```

*注意：应用会自动回退到 CPU 模式运行，因此即便不修复此问题，程序仍可正常使用，只是 OCR 速度会变慢。*
