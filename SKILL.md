---
name: llm-purity-probe
description: >
  多厂商 LLM 纯净度/质量/缓存探针（混合开源）：Claude 深测借鉴 detector/OpenJudge；
  GPT/Gemini/DeepSeek/Kimi/GLM/Qwen 自研；官方 Key、中转、AWS Bedrock；全模型、缓存、Request ID、JSON+PDF。
  触发：/llm-purity-probe、纯净度、测中转、测缓存、串模型、造假、awsb、全模型、deepseek/kimi/glm、Claude 深测。
---

# 多厂商 LLM 纯净度探针（混合架构）

跑 `scripts/probe.py` → **人话结论 + JSON + PDF**。

## ★ 混合策略（必须遵守）

| 场景 | 做法 |
|------|------|
| 多厂商 / 运维扫站 / PDF / req id | **本 skill** |
| Claude 家族 | 基础探针 + **默认深测**（`--deep-claude` / preset 自带） |
| Claude 争议仍不够 | 引导用户装 **claude-detector** 或 **relay-radar**（见 `references/HYBRID.md`） |
| 禁止 | 对外宣称「比 19 探针 detector 更强」——我们是编排 + 多厂商 + 中转适配 |

打印混合说明：

```bash
python3 ~/.grok/skills/llm-purity-probe/scripts/probe.py --print-hybrid-help
```

## ★ 交付铁律（对人说话）

1. **先结论后细节**：推荐/慎用/别用；有缓存说省不省钱；有深测带分数一句。
2. 表格：`模型 | 家族 | 结论 | 一句话`。
3. 标签：**推荐用 / 能用 / 勉强 / 别用**；深测另有：`深测·偏真 / 可用 / 存疑 / 假/挂`。
4. 红灯：`串模型`、`映射`、`厂商脏`、`缓存为0`、`挂了`。
5. Key 脱敏；PDF 在 **下载/llm_purity_probe/\<域名\>/**。
6. 脏点给出 `request_ids_latest.txt` 或表中 id。

## 输入

| 参数 | 说明 |
|------|------|
| `--base` / `--key` | 必填 |
| `--channel` | openai-compat / aws-bedrock-mid / official-* / deepseek-official … |
| `--preset` | claude-mid（**含深测**）/ cn-main / global-main / aws-bedrock-mid（**含深测+缓存**）… |
| `--families` | claude,gpt,gemini,deepseek,kimi,glm,qwen |
| `--models` / `--all-listed` / `--only-listed` | 模型选择 |
| `--fast` | 建议默认加 |
| `--cache` / `--cache-all` | 缓存率 |
| `--deep-claude` / `--deep` | Claude 深测（部分 preset 已默认开） |

## 执行

```bash
# Claude 中转（深测 + 缓存）——推荐
env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
  python3 ~/.grok/skills/llm-purity-probe/scripts/probe.py \
  --base "https://EXAMPLE.com" --key "sk-xxx" \
  --preset claude-mid --fast --cache

# 国内主流（无 Claude 深测）
python3 ~/.grok/skills/llm-purity-probe/scripts/probe.py \
  --base "https://EXAMPLE.com" --key "sk-xxx" \
  --preset cn-main --fast

# 列表全量 + 指定家族深测
python3 ~/.grok/skills/llm-purity-probe/scripts/probe.py \
  --base "https://EXAMPLE.com" --key "sk-xxx" \
  --all-listed --families claude --deep-claude --fast --cache

# AWS Bedrock 类
python3 ~/.grok/skills/llm-purity-probe/scripts/probe.py \
  --base "https://api.vakv.cn" --key "sk-xxx" \
  --preset aws-bedrock-mid

# 外部更重工具（用户要极致 Claude 真伪时口头引导）
# git clone https://github.com/7836246/claude-detector
# npx relay-radar verify
```

依赖：`pip install requests reportlab`。

## 探针项

| 层 | 内容 |
|----|------|
| 基础（全家族） | 身份 / 厂商 / 映射味 / CRT / 数学 / req id |
| 缓存 | 长 system + cache_control ×2 |
| Claude 深测 | 连通、结构、model 回显、身份、厂商、映射、缓存字段、tool、headers |
| 外部 | claude-detector 19 项、relay-radar 行为指纹 |

## 交付检查清单

- [ ] 结论白话（含深测/缓存若启用）
- [ ] 模型表 + 红灯
- [ ] Claude 争议：已说明是否跑了深测，不够则指 HYBRID 外部工具
- [ ] PDF 在下载目录；Key 脱敏
- [ ] 未宣称超过 detector 的能力

## 与 claude-probe

- 只测 Claude 轻量：可用 `claude-probe`
- 纯净度 / 多厂商 / 深测混合：**本 skill**
