from __future__ import annotations

import ctypes
import logging
from math import prod
from pathlib import Path
import sys

import numpy as np


LOG = logging.getLogger(__name__)
INPUT_SHAPE = (1, 8, 4, 1024)
OUTPUT_SHAPE = (1, 8, 16, 1024)
TENSOR_COUNT = 29


def validate_layout(inputs, outputs):
    if (len(inputs) != TENSOR_COUNT or len(outputs) != TENSOR_COUNT
            or tuple(inputs[0]["shape"]) != INPUT_SHAPE
            or tuple(outputs[0]["shape"]) != OUTPUT_SHAPE):
        raise ValueError("Unexpected streaming MSS tensor contract")
    if (any(np.dtype(t["dtype"]) != np.float32 for t in (*inputs, *outputs))
            or any(tuple(a["shape"]) != tuple(b["shape"]) for a, b in zip(inputs[1:], outputs[1:]))):
        raise ValueError("MSS requires matching float32 state tensors")


class CpuRunner:
    device = "cpu"

    def __init__(self, model: Path, config: dict):
        from ai_edge_litert.interpreter import Interpreter

        self.interpreter = Interpreter(model_path=str(model), num_threads=int(config.get("threads", 2)))
        self.interpreter.allocate_tensors()
        self.inputs = self.interpreter.get_input_details()
        self.outputs = self.interpreter.get_output_details()
        validate_layout(self.inputs, self.outputs)
        self.zero = [np.zeros(t["shape"], np.float32) for t in self.inputs[1:]]

    def reset(self):
        self.state = self.zero

    def invoke(self, spectrum: np.ndarray) -> np.ndarray:
        for tensor, data in zip(self.inputs, (spectrum, *self.state)):
            self.interpreter.set_tensor(tensor["index"], data)
        self.interpreter.invoke()
        output, *self.state = [self.interpreter.get_tensor(t["index"]) for t in self.outputs]
        return output


class GpuRunner:
    device = "gpu"

    def __init__(self, model: Path, config: dict):
        from ai_edge_litert.compiled_model import CompiledModel, HardwareAccelerator
        from ai_edge_litert.options import GpuOptions, Options

        compiler_directory = config.get("gpuCompilerDirectory")
        if sys.platform == "win32" and compiler_directory:
            directory = Path(compiler_directory).resolve(strict=True)
            self._shader_compiler = tuple(ctypes.WinDLL(str(directory / name))
                                          for name in ("dxil.dll", "dxcompiler.dll"))

        options = Options(
            hardware_accelerators=HardwareAccelerator.GPU,
            gpu_options=GpuOptions(enforce_f32=True),
        )
        self.model = CompiledModel.from_file(str(model), options=options)
        if not self.model.is_fully_accelerated():
            raise RuntimeError("LiteRT did not fully delegate MSS to the GPU")
        self.initial_inputs = self.model.create_input_buffers(0)
        self.output_banks = (self.model.create_output_buffers(0), self.model.create_output_buffers(0))
        inputs = [buffer.get_tensor_details() for buffer in self.initial_inputs]
        outputs = [buffer.get_tensor_details() for buffer in self.output_banks[0]]
        validate_layout(inputs, outputs)
        for index in range(1, TENSOR_COUNT):
            required = self.model.get_input_buffer_requirements(index)
            produced = self.model.get_output_buffer_requirements(index)
            if (required["buffer_size"] != produced["buffer_size"]
                    or required["supported_types"] != produced["supported_types"]):
                raise RuntimeError(f"GPU state buffer {index} cannot be passed between invocations")
        self.zero = [np.zeros(t["shape"], np.float32) for t in inputs[1:]]

    def reset(self):
        for buffer, data in zip(self.initial_inputs[1:], self.zero):
            buffer.write(data)
        self.inputs = self.initial_inputs
        self.bank = 0

    def invoke(self, spectrum: np.ndarray) -> np.ndarray:
        self.inputs[0].write(spectrum)
        outputs = self.output_banks[self.bank]
        self.model.run_by_index(0, self.inputs, outputs)
        result = outputs[0].read(prod(OUTPUT_SHAPE), np.float32).reshape(OUTPUT_SHAPE)
        self.inputs = [self.initial_inputs[0], *outputs[1:]]
        self.bank ^= 1
        return result


def create_runner(model: Path, config: dict):
    device = config.get("device", "cpu")
    if device not in ("cpu", "gpu", "auto"):
        raise ValueError("MSS device must be cpu, gpu, or auto")
    if device != "cpu":
        try:
            runner = GpuRunner(model, config)
        except (ImportError, OSError, RuntimeError, ValueError):
            if device == "gpu":
                raise
            LOG.warning("MSS GPU initialization failed; using CPU", exc_info=True)
        else:
            LOG.info("MSS uses LiteRT GPU with FP32 and GPU-resident state")
            return runner
    return CpuRunner(model, config)
