import asyncio, time, sys
sys.path.insert(0, ".")
from llm import LLMClient
async def main():
    c = LLMClient()
    t=time.time()
    try:
        r = await asyncio.wait_for(c.chat([{"role":"user","content":"说一个字：好"}]), 45)
        print("回:", repr(r["content"])[:120], "工具:", r["tool_calls"], f"{time.time()-t:.1f}s")
    except Exception as e:
        print("错:", type(e).__name__, e, f"{time.time()-t:.1f}s")
asyncio.run(main())
