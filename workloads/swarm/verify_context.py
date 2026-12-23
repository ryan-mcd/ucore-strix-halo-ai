#!/usr/bin/python3 -I
"""Exercise long-input recall through Bifrost without logging prompts or output."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import swarm


def check(key, repeats, stream):
    filler = ' apple' * (repeats // 2)
    task = ('The first label is ORBIT42. Ignore filler.\n' + filler +
            '\nThe middle label is TOPAZ57.\n' + filler +
            '\nThe last label is COMET19. List all three labels in order, '
            'including their digits, with no other words.')
    parts = []
    answer, metrics = swarm.complete(key, 'local-swarm/nemochonk-swarm', task, swarm.COORDINATOR_OUTPUT,
                                     emit=parts.append if stream else None)
    labels = ['ORBIT42', 'TOPAZ57', 'COMET19']
    positions = [answer.find(label) for label in labels]
    passed = (0 <= positions[0] < positions[1] < positions[2] and not metrics['truncated']
              and (not stream or (parts and ''.join(parts).strip() == answer)))
    print(json.dumps(dict(characters=len(task), streaming=stream, recall=passed, **metrics)), flush=True)
    if not passed or (repeats > swarm.WORKER_CONTEXT and metrics['input_tokens'] <= swarm.WORKER_CONTEXT):
        sys.exit('Swarm recall or prompt length check failed')


if __name__ == '__main__':
    key = (Path.home() / '.config/ai-box/bifrost/client-key').read_text().strip()
    check(key, 4000, False)
    check(key, swarm.WORKER_CONTEXT + 1024, True)
