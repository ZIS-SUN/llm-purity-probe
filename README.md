# llm-purity-probe

[![status](https://img.shields.io/badge/status-0.9%20beta-blue)](.)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

多厂商 LLM **纯净度 / 质量 / 提示词缓存** 探针（**混合开源架构**）。  
面向：中转站排查造假、官方 Key 冒烟、AWS Bedrock 类 Claude 渠道验收。

**版本定位：0.9 Beta** — 运维人员 / 站长自测已经够用；不是学术级「绝对真伪仪」，也不是 19 探针 claude-detector 的替代品。

**人话输出**：推荐用 / 能用 / 勉强 / 别用 + JSON + PDF（默认写到「下载」文件夹）。

## 混合架构（重要）

我们**不假装**比专用 Claude 19 探针更强，而是站在开源肩膀上：

| 能力 | 实现 |
|------|------|
| 多厂商（GLM/Kimi/DeepSeek/GPT/Gemini…） | 本仓库基础探针 |
| Claude 协议深测 | 内嵌 `scripts/deep_claude.py`（借鉴 OpenJudge / claude-detector 思路，**适配中转**） |
| Claude 极致真伪 / Token 审计 | 外挂 [claude-detector](https://github.com/7836246/claude-detector) |
| Opus↔Sonnet 行为掉包 | 外挂 [relay-radar](https://github.com/AetherCore-Dev/relay-radar) |

详见 [`references/HYBRID.md`](references/HYBRID.md)。

## 支持范围

| 家族 | 示例 |
|------|------|
| Claude | haiku/sonnet/opus/fable，含 Anthropic Messages |
| GPT | gpt-4o / gpt-4.1 / o 系列 |
| Gemini | 2.5 pro/flash 等（OpenAI 兼容端点） |
| DeepSeek | chat / reasoner / v3 / r1 |
| Kimi | moonshot / kimi-k2 |
| GLM | 智谱 glm-4 / 4.5 / 4.6 |
| Qwen | qwen-plus / max / qwq |

| 渠道 profile | 场景 |
|--------------|------|
| `openai-compat` | 通用中转（默认） |
| `aws-bedrock-mid` | 标榜 AWS Bedrock 的 Claude 中转 |
| `official-openai` / `official-anthropic` | 官方形态 |
| `deepseek-official` / `moonshot-official` / `zhipu-official` / `dashscope-compat` | 国内官方兼容端 |

## 快速开始

```bash
cd llm-purity-probe
pip install -r requirements.txt

# Claude 中转 + 缓存 + 深测（preset 已默认 deep_claude）
python3 scripts/probe.py \
  --base "https://your-mid.example.com" \
  --key "sk-xxx" \
  --preset claude-mid \
  --fast --cache

# 显式深测 / 混合说明
python3 scripts/probe.py --base ... --key ... --families claude --deep-claude --fast
python3 scripts/probe.py --print-hybrid-help

# 国内主流
python3 scripts/probe.py \
  --base "https://your-mid.example.com" \
  --key "sk-xxx" \
  --preset cn-main --fast

# /v1/models 全量（可过滤家族）
python3 scripts/probe.py \
  --base "https://your-mid.example.com" \
  --key "sk-xxx" \
  --all-listed --families claude,deepseek,kimi --fast --cache

# 列出预设
python3 scripts/probe.py --list-presets
```

## 输出

默认：

```text
~/Downloads/llm_purity_probe/<host>/
  纯净度探针_<host>_<ts>.pdf
  latest.pdf / latest.json
  probe_<ts>.json
  cache_probe_<ts>.json          # 若 --cache
  request_ids_latest.txt         # 脏点 Request ID，可转上游
```

## 测什么

1. **身份**：是否认自己是对应家族，有无串成竞品  
2. **厂商**：公司名是否对  
3. **映射味**：如 `fable` 自称 Sonnet 4.5  
4. **CRT / 数学**：球棒 $0.05、17×19  
5. **缓存**（可选）：长 system + `cache_control` 连打 2 次，看 create/read  
6. **Request ID**：`msg_bdrk_*` / `chatcmpl-*` / 头字段，方便上游对日志  

> 身份自报 ≠ 官方认证，但「映射到旧模型 / 厂商答错」是硬线索。

## 配置

编辑 `references/model_catalog.json`：

- `families.*.defaults`：默认模型列表  
- `presets`：一键场景  
- `channels`：官方 base / 双协议  

欢迎 PR 补充模型名与渠道。

## 作为 Agent Skill

- Grok / Claude Code：把本目录放到 `~/.grok/skills/llm-purity-probe/` 或项目 `.grok/skills/`  
- 入口说明见 `SKILL.md`  
- 触发词：纯净度、测中转、测缓存、串模型、全模型测试  

## 效果预期（给使用者看清楚）

| 你能得到 | 你不要指望 |
|----------|------------|
| 串模型 / 厂商脏回答 / fable·sonnet-5 挂 4.5 | 100% 证明官方 Anthropic 直连 |
| 缓存能不能省钱 | 替代 claude-detector 全套 19 探针 |
| Request ID 甩给上游 | 被动行为指纹（那是 relay-radar） |
| 七家族一键扫 + PDF | 每个中转 /v1/models 都拉得动 |

**Claude 争议升级路径**：本工具 `--deep-claude` → 仍不够再上 [claude-detector](https://github.com/7836246/claude-detector) / [relay-radar](https://github.com/AetherCore-Dev/relay-radar)。

## 已知限制（0.9）

1. 身份靠模型自报 + 协议字段，可被精修 system 糊弄（黑盒上限）。  
2. 非 Claude 家族深测弱于 Claude（多厂商以基础探针为主）。  
3. 部分站关掉 `/v1/models`，需 `--models` 手填。  
4. 深测 + 缓存全量模型较慢（可先 `--fast` 再对嫌疑模型 `--deep-claude`）。  
5. 尚无完整自动化测试套件（欢迎 PR）。

## 安全

- 报告默认 **脱敏 Key**  
- 请勿把完整 Key 提交到 git  
- 仅对你有权测试的 endpoint 发起请求  

## License

MIT（可按你开源仓库再改 SPDX）。

## 致谢

- 从 `claude-probe` 演化：多家族、渠道 profile、全量 models、Request ID、下载目录报告  
- 深测思路： [OpenJudge claude-authenticity](https://github.com/agentscope-ai/OpenJudge)、[claude-detector](https://github.com/7836246/claude-detector)、[relay-radar](https://github.com/AetherCore-Dev/relay-radar)、社区 claude-verify 系列
