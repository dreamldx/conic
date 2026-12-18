# 系统提示 / 动态提示结构对比

日期:2026-10-25

对比对象:OpenClaw、Hermes Agent、Codex、DeepSeek Harness、Claude Agent SDK(Python),并用官方文档与本机 Claude Code 2.1.296 的真实请求抓包做交叉验证。

## 0. 仓库与来源

| 目录 | 来源 | 备注 |
|---|---|---|
| `openclaw` | github.com/openclaw/openclaw | 浅克隆 |
| `hermes-agent` | github.com/NousResearch/hermes-agent | 浅克隆 |
| `codex` | github.com/openai/codex | 浅克隆 |
| `deepseek-harness` | github.com/deepseek-ai/deepseek-harness | 浅克隆("horness"按此理解) |
| `claude-agent-sdk-python` | github.com/anthropics/claude-agent-sdk-python | 只是 CLI 封装,不含 Claude Code 提示正文 |
| `claude-code-zip/claude-code-main` | 用户提供的 `claude-code-main.zip` | SinghCoder/claude-code 已被 GitHub 禁用(403),改用本地 zip |

关于 zip:它是 instructkr 的 "Claude Code Python Porting Workspace",只有很薄的 Python 骨架(`context.py` 16 行、`query_engine.py` 32 行、`runtime.py` 55 行)。`reference_data/*.json` 只列了原 TypeScript 的文件名(如 `constants/prompts.ts`、各工具的 `prompt.ts`),没有任何提示正文,因此无法用它分析提示结构。

---

## 1. 各项目的静态系统提示与动态提示

### 1.1 Hermes Agent

位置:`agent/system_prompt.py`、`prompt_builder.py`、`turn_context.py`、`turn_request_assembly.py`、`memory_context.py`、`prompt_cache_boundary.py`。

每个会话只构建一次系统提示,只有上下文压缩才会重建,目的是让前缀缓存一直有效。

**系统提示分三层,用 `\n\n` 拼接:**

1. **stable(稳定层)**:身份(`DEFAULT_AGENT_IDENTITY`)、帮助指引;工具使用强制、执行指引、并行工具调用等指引(按模型名匹配开关,DeepSeek / Kimi / Qwen 一类会命中执行指引);固定 skill、编码简报、平台提示。
2. **context(上下文层)**:调用方传入的 `system_message`、工作区快照、AGENTS.md 等项目文件、环境探针、平台提示。
3. **volatile(易变层)**:skills 索引、记忆、USER.md、外部记忆提供者、插件段落、profile 行、`Conversation started:` 时间戳、运行环境提示块。

设计细节:
- 时间戳取自会话 ID 里的创建时间而不是当前时间,每次重建字节一致。
- 插件段落在会话内冻结,恢复会话时从已保存的提示里解析回来。

**动态注入(每轮,不进缓存的系统提示):**
- `ephemeral_system_prompt` 只在 API 调用时拼到系统提示后面。
- 记忆预取结果用 `<memory-context>` 围栏包住,与 `pre_llm_call` 插件上下文一起追加到当次用户消息里。
- MoA 聚合结果、`prefill_messages` 在 `turn_request_assembly.py` 里按请求注入。
- 缓存断点由 `prompt_caching.py` 在所有改动完成后最后规划;Skill / Cron 的大块脚手架用 `prompt_cache_boundary.py` 登记稳定前缀。

### 1.2 OpenClaw

位置:`src/agents/system-prompt.ts`(945 行)、`docs/concepts/system-prompt.md`。

**分层:** `buildAgentSystemPrompt` 是纯渲染函数;`buildConfiguredAgentSystemPrompt` 套用配置;各运行时适配器(嵌入式、CLI、压缩)收集实时信息后调用。

**用显式的 `SYSTEM_PROMPT_CACHE_BOUNDARY` 标记分上下两半:**

- **边界之上(稳定前缀,按 sha256 做 LRU 缓存)**:开头一句 "You are a personal assistant running inside OpenClaw."、Execution Bias、Promised Work、provider 的 stable prefix、通用 Runtime Context 说明、工作区说明、Bootstrap、注入的 Workspace Files(Project Context)。
- **边界之下(易变)**:Tooling、Skills、Memory Recall、Model Aliases、Care、Documentation、Sandbox、Messaging、Voice、Group Chat、Reactions,以及末尾的 `## Runtime` 单行。

**Provider 可以:** 替换三个命名段(`interaction_style`、`tool_call_style`、`execution_bias`);在边界上方注入 stable prefix;在边界下方注入 dynamic suffix。

**动态提示:** 日期、时区、exec 会话、子 agent、媒体任务进度放在单独的类型化 runtime-context 消息里,新快照覆盖同类旧快照,`_json` 字段按"被引用的数据"处理。在 Anthropic 直连和 OpenAI Responses 路径上,刷新的段落作为指令消息追加在当前用户消息之后,不改动之前的字节。

另有 `promptMode`:`full` / `minimal`(子 agent)/ `none`。

### 1.3 Codex(Rust)

位置:`codex-rs/core/src/session/mod.rs` 的 `build_initial_context_with_world_state`、`core/src/context/`、`context_manager/updates.rs`、`core/*_prompt.md`。

**系统提示(base instructions):** 按模型分文件的静态文本(如 `gpt_5_2_prompt.md`),含人设、AGENTS.md 规范、工作方式、沙箱与审批等章节。

**初始上下文不放在系统提示里,而是作为多条消息放入对话历史:**
- **developer 消息**:权限与沙箱、协作模式、模型切换说明、插件/应用/工具指引、多 agent 提示、托管开发者指令等,由 fragment 拼成一条或几条。
- **contextual user 消息**:AGENTS.md、`<environment_context>`(cwd、shell、日期、时区、网络、文件系统权限)。
- guardian 的策略提示单独成一条 developer 消息。
- 每个 fragment 带放置策略:`Prefix` / `Standalone` / `Mergeable`。

**动态部分是"世界状态"差量更新:** 每个 section(`EnvironmentsState`、`PermissionsState`、`ToolsState`、`CollaborationModeState` 等)实现 `WorldStateSection`,每轮与上一轮状态比较(`PreviousSectionState` → `SectionTransition`),只对变化部分追加更新消息;压缩后重新装入初始上下文。(该机制我只读了结构和类型声明,未逐个核对 trait 实现。)

### 1.4 DeepSeek Harness(TypeScript)

位置:`packages/core/system-prompt/`、`packages/core/agent-loop/`、`packages/context/*`。

**`PromptAssembly { sections, tools }`:** 系统提示文本段和工具 schema 在同一服务里组装;每个模型步骤调用一次 `assemble(context)`,经过 `system-prompt/assemble` waterfall(插件可改写),再由 `renderPrompt` 渲染。

**系统提示:** 按数值 `order` 升序拼接,order 相同按名字排序,空段丢弃:
- `−1000` 固定开头 "You are an AI agent powered by DeepSeek Harness."
- `0` persona 前缀
- 中间为各插件指引(工具指引、tools SDK 文档等)
- `10000` harness 源码路径、`10100` Web 界面、`10200` persona 后缀

另有 `{{variable}}` 插值(未解析的变量直接报错)、作用域覆盖(agent 级段遮蔽同名全局段)、`complete: true` 段可成为整个系统提示。

**动态提示:** Section 与 Context 是两类输入。动态 context(如 `time-context`)渲染成带来源标记的 **user 角色快照消息**写进持久历史;`time-context` 默认每 10 分钟刷新,内容为时间戳、时区、距上条消息的间隔。系统提示本身以历史中的 system 节点存在;路由声明 `systemPromptUpdate: 'in-history'` 时,变化后的提示追加在已缓存历史之后以保住前缀。

### 1.5 Claude Agent SDK(Python)

SDK 只是 CLI 的封装(`_internal/transport/subprocess_cli.py`):
- `system_prompt=None` → 传 `--system-prompt ""`(空提示)。
- `str` / `custom` → 整体替换。
- `file` → `--system-prompt-file`。
- `{"type":"preset","preset":"claude_code","append":...}` → `--append-system-prompt`。
- `exclude_dynamic_sections=True` → 把工作目录、自动记忆、git 状态等按用户变化的段落从系统提示移到首条用户消息,使系统提示可跨用户共享缓存。

---

## 2. 横向对比

| 维度 | Hermes | OpenClaw | Codex | DS Harness | Claude Code |
|---|---|---|---|---|---|
| 静态/动态分界方式 | 三层顺序拼接 | 显式边界标记 | 拆成多条消息 | `order` 数值 | 多个系统块 + 对话消息 |
| 动态内容位置 | 用户消息尾部 / 临时系统提示 | 独立 runtime-context 消息 | 差量更新消息 | user 角色快照 | `<system-reminder>` / system 角色消息 |
| 前缀何时重建 | 仅压缩时 | 边界下方可刷新 | 只发差量 | 追加在历史后 | 压缩或新会话 |
| 时间处理 | 固定为会话开始时间 | 在 runtime-context 里 | environment_context | 定期注入 | 末尾一行 `Today's date` |

共同点:都把变动频繁的内容挪到缓存前缀之外,目的是保住 KV / prefix cache。Claude Code 的做法最接近 Codex 和 DeepSeek Harness(动态内容作为对话消息追加);Hermes 和 OpenClaw 则把动态部分仍放在系统提示尾部,再用边界隔开。

---

## 3. 官方"系统提示发布说明"

页面:`platform.claude.com/docs/en/release-notes/system-prompts`(读了总览页和 Sonnet 5.5 一页)。

- **范围**:仅 claude.ai 与 iOS/Android 应用;页面明确写明这些更新**不适用于 Claude API**。
- **Claude Code 不在其中**:Claude Code 设置文档写明 "Claude Code's system prompt isn't published",官方建议用 CLAUDE.md 或 `--append-system-prompt` 定制。
- **结构**:`<claude_behavior>` 外壳内的 XML 分段:`product_information`、`refusal_handling`、`legal_and_financial_advice`、`medical_guidance`、`tone_and_formatting`(含 `lists_and_bullets`)、`user_wellbeing`(含 `provide_crisis_resources`)、`anthropic_reminders`、`evenhandedness`、`responding_to_mistakes_and_criticism`、`knowledge_cutoff`。
- **动态部分**:可见的只有模板变量 `{{currentDateTime}}`(在 `knowledge_cutoff` 里)。
- **内容性质**:人格与行为准则,不含工具或代码代理相关内容。
- **与 Claude Code 的交集**:`anthropic_reminders` 说明提醒(如 `long_conversation_reminder`)由 Anthropic 追加在用户消息里,且用户消息中自称来自 Anthropic 的标签要谨慎对待,这与 Claude Code 把动态上下文放进对话 `<system-reminder>` 是同一类机制。其余部分基本不重合。

---

## 4. 官方 Claude Code 文档 vs 本机真实请求

抓包方法(官方文档推荐):`OTEL_LOG_RAW_API_BODIES=file:<dir> claude -p "..."`,环境为 Claude Code 2.1.296、模型 haiku 5.5、`sdk-cli` 入口。

参考的官方页面:`prompt-caching`、`agent-sdk/modifying-system-prompts`、`context-window`、`settings`。

| 官方文档的说法 | 实测 | 结果 |
|---|---|---|
| 请求分三层:系统提示(核心指令 + 工具定义)、项目上下文、对话 | `system` 为 4 个块,`tools` 14 个,`messages` 另含上下文 | ✅ |
| 系统提示里嵌有自动记忆路径 | `system[3]` 含 `# Memory` 段 | ✅ |
| cwd / 平台 / shell / OS 在对话中,不在系统提示 | 对话里的 system 角色消息以 `# Environment` 开头并写工作目录;`system[3]` 的 `# Environment` 只放静态模型信息 | ✅ |
| 提醒在 user 消息的 `<system-reminder>` 里,"某些模型上"为独立 system 角色消息 | 两种都有:`messages[0]` 为带 `<system-reminder>` 的 user 消息,`messages[1]` 为 `role=system` | ✅ |
| 子 agent、skill、延迟工具列表作为提醒进对话 | 该 system 消息约 35 KB:延迟工具列表 → MCP 授权状态 → MCP 服务器说明 → skills 列表 → 末行 `Today's date is ...` | ✅ |
| 主对话在订阅下用 1 小时缓存 | 三个断点均为 `ttl: 1h`;`ephemeral_1h_input_tokens: 29186` | ✅ |
| 静态/动态可拆成两块,各带断点 | `system[2]`(约 1.6 KB)断点 `scope: global`;`system[3]` 为普通 1h 断点 | ✅ |
| CLAUDE.md 注入对话 | 抓包目录没有 CLAUDE.md | ⚠️ 未验证 |
| `advisor` 工具定义在缓存断点之后 | 工具列表有 `advisor`,未分析断点位置 | ⚠️ 未验证 |

### 4.1 实测请求的骨架

```text
system[0]  计费头(cc_version / cc_entrypoint / ...),无断点
system[1]  身份行(sdk-cli 入口:"You are a Claude agent, built on Anthropic's Claude Agent SDK.")
system[2]  # Harness           ← cache_control: 1h, scope=global(可跨用户共享)
system[3]  # Session-specific guidance / # Memory / # Environment(静态模型信息)/ # Context management
                              ← cache_control: 1h
tools      14 个(含 ToolSearch、DeferredToolPlaceholder、advisor)
messages[0]  role=user    <system-reminder>(用户上下文)+ 用户提示
messages[1]  role=system  # Environment(cwd 等)→ 新可用工具 → 延迟工具列表 → MCP 状态/说明
                          → skills 列表 → "Today's date is ..."(末行)
                          末尾 3 个空块,最后一个带 cache_control: 1h
betas      含 mid-conversation-system-2026-04-07、extended-cache-ttl、prompt-caching-scope 等
```

### 4.2 抓包里文档没写的细节

- `system[0]` 是计费头,不带缓存断点。
- 身份行随入口变化:这次是 `-p`(sdk-cli),交互模式下可能不同(未抓)。
- `mid-conversation-system-2026-04-07` 这个 beta 头是对话中间能出现 `role=system` 消息的依据。
- 动态日期放在整条 system 消息的最末,与 Hermes 的"时间戳放最后"思路一致。

---

## 5. 局限

- 抓包只覆盖一次 `-p` 调用,且是本机配置(已装插件、MCP、skills)下的请求,35 KB 那一段带有该环境特征,不代表默认配置。
- 未验证:CLAUDE.md 注入位置、plan mode、压缩后的重建、`advisor` 的断点位置。
- Codex 的世界状态差量机制与 DS Harness 的 agent-loop 只看了结构与文档,未逐行核对。
- 抓下来的原始请求体含个人标识信息,保存在本次会话的 scratchpad 目录,未写入本文。

## 6. 后续可做

- 在带 CLAUDE.md 的项目目录里再抓一次,验证项目上下文位置。
- 抓交互模式(非 `-p`)的请求,对比身份行与系统块差异。
- 对 Codex 的 `WorldStateSection` 与 DS Harness 的 `agent-loop` 做逐行核对。

---

## 7. 每个框架的具体例子

标注"真实"的来自仓库快照/测试断言或实际抓包;标注"还原"的是按源码真实常量和拼接顺序手工还原,不是运行输出(Hermes 的运行被权限拦截,未执行克隆代码)。

### 7.1 Codex —— 真实快照:第二轮切换 cwd

来源:`core/tests/suite/snapshots/..._cwd_change_refreshes_agents.snap`。场景:第二轮把 cwd 切到另一个带不同 AGENTS.md 的目录。

```text
-- request 1 (first turn in agents_one) --
00 message/developer:     <MODEL_INSTRUCTIONS>
01 message/developer[2]:  <SKILLS_INSTRUCTIONS>, <PERMISSIONS_INSTRUCTIONS>
02 message/user[2]:       <AGENTS_MD>, <ENVIRONMENT_CONTEXT>
03 message/user:          first turn in agents_one
-- request 2 (second turn in agents_two) --
04 message/assistant:     turn one complete
05 message/user[2]:       <AGENTS_MD>, <ENVIRONMENT_CONTEXT>      ← 只因 cwd 变化而重发
06 message/user:          second turn in agents_two
```

要点:developer 消息(模型指令、skills、权限)第二轮没有重发;只有变化的 AGENTS.md 与环境上下文作为新的 user 消息追加。

`<environment_context>` 差量的真实渲染(`environment_tests` 快照):日期、时区、网络、文件系统变化时,只渲染变化后的内容:

```xml
<environment_context>
  <current_date>2026-06-20</current_date>
  <timezone>America/Los_Angeles</timezone>
  <network enabled="true"><allowed>new.example.com</allowed><denied>blocked.example.com</denied></network>
  <filesystem><permission_profile type="external"><file_system type="external" /></permission_profile></filesystem>
</environment_context>
```

### 7.2 DeepSeek Harness —— 真实测试:section 排序 + 动态 context 分离

来源:`packages/core/system-prompt/tests/system-prompt.spec.ts` "assembles sections in order ..."。

```ts
ctx.systemPrompt.section({ name: 'cwd',   order: 20, text: () => 'cwd: /tmp' })
ctx.systemPrompt.section({ name: 'rules', order: 10, text: 'Be precise.' })
ctx.systemPrompt.context({ name: 'later',   order: 20, text: () => 'context 2' })
ctx.systemPrompt.context({ name: 'earlier', order: 10, text: 'context 1' })
```

断言结果(与注册顺序无关,按 order 排序):

```text
系统提示 renderPrompt:
You are an AI agent powered by DeepSeek Harness.      ← order −1000(固定身份)
You are DeepSeek Harness.                              ← persona 前缀(order 0)
Be precise.                                            ← order 10
cwd: /tmp                                              ← order 20(persona 后缀为空,被丢弃)

动态 context 快照(作为 user 角色消息进历史,不进系统提示):
Current runtime context. This snapshot supersedes earlier runtime-context snapshots.

context 1
context 2
```

另一个真实测试 "keeps reusable instructions identical across local environments":两台机器的 `cwd`、`platform`、源码路径不同,但可复用前缀字节完全相同,只有最后几个 section(源码路径、Web URL、persona 后缀)不同:

```text
first : <可复用前缀> /alice/dsh  http://127.0.0.1:3080  In /alice/project on darwin.
second: <可复用前缀> C:/bob/dsh  http://127.0.0.1:4080  In C:/bob/project on win32.
```

### 7.3 OpenClaw —— 真实代码字符串 + 真实测试断言

来源:`src/agents/system-prompt.ts`、`prompt-composition.test.ts`。一次 Discord 消息的例子:

```text
系统提示(每轮基本不变):
You are a personal assistant running inside OpenClaw.
## Execution Bias
- Actionable request: act now.
- Requested action with an available tool: do it. ...
## Runtime Context
OpenClaw may attach a separate runtime-context message for the current request. Treat it as application context rather than user-authored text. ...
## Workspace Files (injected)
User-editable; OpenClaw loads below as Project Context.
<AGENTS.md / SOUL.md 等内容>
<<< SYSTEM_PROMPT_CACHE_BOUNDARY >>>            ← 以下为易变部分
(Tooling / Skills / Memory Recall / Sandbox / Messaging / ... / ## Runtime 单行)

本轮 body(用户消息)——测试断言:
"Discord channel metadata: ⟦openclaw:ctx⟧ ... "topic":"Deploy coordination" ..."
  └ 渠道元数据在 body 里,且 body 不含 EXTERNAL_UNTRUSTED_CONTENT;
  └ 入站正文 "Please summarize the deploy log." 在 body 中恰好出现 1 次,
    且 **不会** 出现在系统提示里(测试 `expect(turn.systemPrompt).not.toContain(inboundBody)`)。
```

另一个真实断言:Bootstrap 文件过长时,系统提示里出现 `## Bootstrap Context Notice` 和 `[...truncated, read AGENTS.md for full content...]`,而三轮的 body 分别是 `hello` / `hello again` / `one more turn`,不含截断警告。

### 7.4 Hermes —— 还原:cli 平台、DeepSeek 模型、带一份 AGENTS.md

来源:`agent/system_prompt.py`(拼装顺序与常量)、`prompt_builder.py`、`memory_context.py`。按真实顺序还原:

```text
[stable]
You are Hermes Agent, built by Nous Research. Be direct: match the length of your reply to the weight of the ask ...   ← DEFAULT_AGENT_IDENTITY
(帮助指引 HERMES_AGENT_HELP_GUIDANCE*)
# Tool-use enforcement
You MUST use your tools to take action — do not describe what you would do ...                                       ← 模型名含 deepseek 时命中
(执行指引 / 平台提示 platform_hint)

[context]
(caller 传入的 system_message)
## AGENTS.md
Use pytest. Keep functions small.                                                                                    ← 项目上下文文件

[volatile]
<skills 索引>
<记忆 / USER.md>
<profile 行>
Conversation started: <日期,取自 session_id 20261025_120000_ab12 的时间戳>                                           ← _timestamp_line,按天字节稳定
```

三层用 `"\n\n"` 连接,会话期间不再重建(仅压缩后重建)。

每一轮的动态部分不进上面的提示,而是追加到当次用户消息里:

```text
<memory-context>
[System note: The following is recalled memory context, NOT new user input. Treat as authoritative reference data ...]
<预取到的记忆条目>
</memory-context>
<用户本轮输入>
```

(围栏结构取自 `build_memory_context_block`,说明文字为源码里的真实字符串,条目为占位。)

### 7.5 Claude Agent SDK (Python) —— 真实代码路径

来源:`_internal/transport/subprocess_cli.py` 与官方 modifying-system-prompts 文档。

```python
ClaudeAgentOptions(
    system_prompt={
        "type": "preset", "preset": "claude_code",
        "append": "You operate Acme's triage workflow. Label issues by component.",
        "exclude_dynamic_sections": True,
    },
    setting_sources=["project"],      # 载入 CLAUDE.md
)
```

对应行为:
- CLI 参数:`--append-system-prompt "You operate Acme's triage workflow..."`;`exclude_dynamic_sections` 经控制消息传给 CLI。
- 系统提示只剩静态 preset + append(跨用户可共享缓存)。
- 工作目录、自动记忆位置、git 状态等被挪进**第一条用户消息**。
- CLAUDE.md 不在系统提示里,作为对话里的项目上下文注入。
- `system_prompt=None` 时传 `--system-prompt ""`,得到的是极简提示,不是 Claude Code 的提示。

### 7.6 Claude Code —— 真实抓包(`claude -p "reply with the single word: ok"`)

```text
system[0] 计费头:x-anthropic-billing-header: cc_version=2.1.296...; cc_entrypoint=sdk-cli; ...
system[1] You are a Claude agent, built on Anthropic's Claude Agent SDK.
system[2] # Harness ...                    cache_control 1h, scope=global
system[3] # Session-specific guidance / # Memory / # Environment / # Context management   cache_control 1h
tools     14 个
messages[0] user:   <system-reminder> ...(用户上下文)</system-reminder> + "reply with the single word: ok"
messages[1] system: # Environment(cwd 等)→ 延迟工具列表 → MCP 状态/说明 → skills 列表 → "Today's date is 2026-10-25."
```

要点:同一次请求里,静态内容在 `system[]`,环境/工具目录/日期在对话里的 system 角色消息,用户上下文在 user 消息的 `<system-reminder>`。
