"""Run inside the offline ROCm container. Never start a listener."""
import importlib.metadata
import sys


def main(path, context, sessions):
    for name in ('vllm', 'vllm-gguf-plugin', 'gguf', 'transformers', 'torch'):
        try:
            print(name, importlib.metadata.version(name))
        except importlib.metadata.PackageNotFoundError:
            print(name, 'absent')

    import torch
    from vllm import LLM, SamplingParams
    from vllm.model_executor.models import ModelRegistry

    print('GPU', torch.cuda.get_device_properties(0).gcnArchName)
    print('Matching vLLM architectures', sorted(
        arch for arch in ModelRegistry.get_supported_archs()
        if 'mistral5' in arch.lower() or 'nemochonk' in arch.lower()))
    engine = LLM(model=path, max_model_len=context, max_num_seqs=sessions,
                 quantization='gguf', load_format='gguf', enforce_eager=True)
    results = engine.generate(['The first five prime numbers are'],
                              SamplingParams(temperature=0, max_tokens=32))
    output = results[0].outputs[0]
    if not output.token_ids or not output.text.strip():
        raise RuntimeError('No text generated')
    print('Generated tokens', len(output.token_ids))
    print('Sample', repr(output.text))


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
