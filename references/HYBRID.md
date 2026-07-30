# 混合架构 Hybrid

本仓库**不当唯一最强 Claude 真伪仪**，而是：

```
┌─────────────────────────────────────────────────────┐
│  llm-purity-probe（本仓库）                          │
│  · 多厂商基础探针（GLM/Kimi/DeepSeek/GPT/…）         │
│  · 缓存率 / Request ID / PDF / Agent 人话交付       │
│  · Claude：内嵌 deep_claude.py 协议深测              │
└───────────────┬─────────────────────────────────────┘
                │ Claude 要更重时
    ┌───────────┴───────────┐
    ▼                       ▼
claude-detector          relay-radar
19 黑盒探针              行为指纹掉包
token 审计               计费虚增
```

## 内嵌深测（默认可用）

```bash
# 对 Claude 家族追加深测
python3 scripts/probe.py \
  --base "https://mid.example.com" --key "sk-xxx" \
  --preset claude-mid --fast --cache
# preset 已带 deep_claude；也可显式：
#   --deep-claude  或  --deep

# 单独跑深测模块
python3 scripts/deep_claude.py \
  --base "https://mid.example.com" --key "sk-xxx" \
  --model claude-sonnet-4-6
```

`deep_claude.py` 借鉴：

| 来源 | 借鉴点 |
|------|--------|
| [OpenJudge claude-authenticity](https://github.com/agentscope-ai/OpenJudge) / claude-verify | 加权检查、结构/身份/配置字段 |
| [claude-detector](https://github.com/7836246/claude-detector) | model echo、tool 形态、cache、request id |

**中转适配**：不把「Claude Code / CLI」当硬门槛（Bedrock 真 Claude 也会挂）。

## 外部更重工具（可选安装）

### 1) claude-detector — Claude 协议级 19 探针

```bash
git clone https://github.com/7836246/claude-detector.git
cd claude-detector && npm i && npm run dev
# 浏览器打开本地页，填 endpoint + key + model
# 或 Docker：见上游 README
```

适合：客户争议「是不是真 Claude / 逆向 / 虚报 token」。

### 2) relay-radar — Opus↔Sonnet 行为掉包 + 计费

```bash
export RELAY_KEY="sk-xxx"
npx relay-radar init
# 编辑 relay-radar.json 填 baseUrl
npx relay-radar verify
# 或被动：npx relay-radar monitor
```

适合：怀疑「买了 Opus 给的 Sonnet」、隐藏 prompt 灌水。

### 3) OpenJudge skill 原文

Agent 可直接加载：

`https://github.com/agentscope-ai/OpenJudge/blob/main/skills/claude-authenticity/SKILL.md`

注意：其部分项偏 **Claude Code 身份**，对纯 Bedrock 中转可能过严；本仓库 `deep_claude` 更适合中转。

## 怎么选

| 你的问题 | 用什么 |
|----------|--------|
| 多厂商一起扫 + PDF + 给上游 id | **本仓库** |
| Claude 中转掺假争议 | **本仓库 --deep-claude** → 不够再上 **claude-detector** |
| Opus 被换成 Sonnet | **relay-radar verify** |
| 只要 Claude Code 是否正版 CLI 通道 | OpenJudge / claude-verify |

## 开源致谢

- OpenJudge / claude-authenticity — agentscope-ai  
- claude-verify — Tairitsua 等社区实现  
- claude-detector — 7836246 / anthropic.mom 思路  
- relay-radar — AetherCore-Dev  

本仓库 MIT；引用思路请保留上述项目许可证与链接。
