# 炉素工坊（Web HUD）

体素/工坊风对话窗 ＋ 三视槽 ＋ glTF 预览。

对话提交走 **S1 ingest**，不假装生成。纯文字得到 `research_then_concept`，这一刀还不出模。三视齐了要人点「确认三视」（过门 C）才能开炉。

```bash
PYTHONPATH=src python -m svox serve --port 8765
# 打开 http://127.0.0.1:8765/
```

「试炼红盒子」会加载 `refs/examples/box/` 三视图并收件；确认三视后再开炉。
