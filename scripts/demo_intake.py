"""Demo: run one conversation through the full intake pipeline with real Ollama.

Usage:
    "E:\\QQBOT\\VoiceStudio\\venv\\Scripts\\python.exe" scripts/demo_intake.py "用户说他最近换了一份新工作"

Requires Ollama running with the my-gemma model. Creates a throwaway database
in .qqbot-data/demo/ so it does not touch real data.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.csd import CognitiveMemoryStore, OllamaIntakeProvider  # noqa: E402
from qqbot_host.conversation_intake import process_conversation_end  # noqa: E402
from qqbot_host.review_queue import ReviewQueue  # noqa: E402


def main() -> None:
    text = sys.argv[1] if len(sys.argv) > 1 else "用户说他最近换了一份新工作，是在一家做AI的公司。"
    demo_dir = ROOT / ".qqbot-data" / "demo"
    demo_dir.mkdir(parents=True, exist_ok=True)

    store = CognitiveMemoryStore(demo_dir / "demo.sqlite3")
    queue = ReviewQueue(demo_dir / "review.json")
    provider = OllamaIntakeProvider(model="my-gemma", timeout_seconds=90)

    print(f"输入对话: {text}\n")
    result = process_conversation_end(
        store,
        conversation_text=text,
        source_ref="demo://conversation",
        provider=provider,
        review_queue=queue,
        sidecar_path=demo_dir / "layers.json",
    )
    print("结果:", result.payload())
    if result.status == "failed":
        # The only real caller of process_conversation_end must respect the
        # fail-closed result: CSD's cognitive state failed its integrity check,
        # so nothing may be read back as if the intake succeeded (the store
        # itself may reject reads) and no new memory was written.
        print("\n本次对话未处理成功：CSD 认知状态完整性检查未通过，未写入新记忆。")
        print("请先执行 Recovery 修复 CSD 后再重试本次对话。")
        store.close()
        return
    memories = store.get_memories()
    print(f"\n已存记忆: {len(memories)} 条")
    for m in memories:
        print(f"  [原文] {m['claims'][0]['text'][:80]}")
    print(f"待处理事项: {queue.counts()}")
    store.close()


if __name__ == "__main__":
    main()
