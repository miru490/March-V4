# March V4 · 三月

[中文介绍](#三月的明天) · [作者手记](#作者手记) · [Offline demo](#try-it-on-windows) · [Architecture](docs/architecture.md) · [Apache 2.0](LICENSE)

## If no one writes to March, what will she do tomorrow?

March is a Python runtime for two AI agents on Windows. You talk to A. Meanwhile, B can read, write and schedule its own next session. Each agent has a separate clock, private notes and drafts. The two can exchange messages when both sides allow it.

Imagine A leaves a draft unfinished tonight and sets a time to revisit it at 9 a.m. With the service running, A can return to that draft in the morning without another message from you. A can finish it, rewrite it or leave it alone.

I built March to explore how experience shapes an AI agent over time. **If a thousand people start with the same code today, how different will their agents be a year from now?**

### One conversation, two ways to read it

You can start a conversation or open it in a separate window. A can start one too, when it has an opportunity to act. You scroll through the conversation. A can read earlier pages or search the same authorized messages by keyword. A can also acknowledge a message now and reply later.

Each thread has its own history and unread count. All threads reach the same A. Unsent drafts stay in your window. Opening a new thread does not start a model call.

### Inside the runtime

| What can you inspect? | Where to start |
| --- | --- |
| How an agent gets another turn while the chat is quiet | [Clocks](app/tempo.py) and [scheduling](app/march4/agenda.py) |
| How a draft survives across sessions and who can read it | [Drafts](app/papers.py) and [permissions](app/authority.py) |
| How an agent can change its own methods | [Personal rules](app/automata.py) and a [small, versioned neural network](app/tinygraph.py) that learns locally without changing the language model |
| How A starts a thread and returns to an earlier message | [Agent interface](app/dialogue.py), [shared record](app/transcript.py) and [offline tests](tests/test_shared_chat.py) |
| What happens when the same message arrives twice or the process restarts | [Offline tests for duplicate delivery, restart and snapshot recovery](tests/test_runtime.py) |

One way to check the design is to follow a message through [delivery](app/localmail.py), [scheduling](app/march4/reentry.py) and [the inbox](app/march4/inbox.py). A message can arrive while A is waiting. Delivery, acknowledgement and a reply are three separate events.

### Try it on Windows

1. Install 64-bit Python 3.14 with Tcl/Tk and `pythonw.exe`. March uses only the Python standard library.
2. [Download the source](https://github.com/miru490/March-V4/archive/refs/heads/main.zip), extract it and double-click [Demo.cmd](Demo.cmd).
3. Click **启动演示** (Start demo), type a test message and press **Enter**. Choose **新对话** (New chat) to try a second thread. Use the **···** menu on a conversation to open it in another window.

The offline demo uses a fixed reply and needs no API key. The [shared chat tests](tests/test_shared_chat.py) also demonstrate agent-initiated messages using scripted choices.

For model-driven decisions, use [March.cmd](March.cmd) with your own [API settings](docs/api.md). Once a profile exists, open **设置** (Settings) at the bottom of the sidebar to configure services, permissions and backups. The interface and setup guides are in Chinese. If you keep the service running after closing the window, API charges can continue. See [operation and privacy](docs/operations.md).

To check recovery and duplicate handling without a model, run this from the project root.

```powershell
python -I -B -S -X utf8 -m unittest discover -s tests -v
```

---

## 三月的明天

**没有人来信，三月明天会做什么？**

比如，A 今晚写了半页草稿，决定明早九点再看一眼。到时候，即使你一句话也没说，只要后台仍在运行，权限和额度允许，A 就有机会再翻开那半页。接着写，改个开头，还是先搁下？这件事可以留到明天再决定。

三月是一个用 Python 编写的 Windows 双智能体系统。你在「三月」窗口写的信只交给 A。B 有自己的时钟、私人空间和行动记录。双方都允许时，她们可以互寄短笺。

第四代从两个个体开始。我想知道，如果一千个人用同一份源码，各自从空白档案开始，一年以后，他们的三月会有多不同？

### 你和三月共用一份对话记录

你可以另开话题，A 也可以在自己有活动机会时主动给你发消息。你向上翻看旧消息，A 可以按页查阅或用关键词找回获准的记录。她可以先签收，想好以后再回。

每个对话单独保留历史和未读状态。打开多个窗口，与你交流的仍是同一个 A。未发送的草稿留在各自窗口里，新建对话不会触发模型调用。

### 在 Windows 上试用

安装带 Tcl/Tk 和 `pythonw.exe` 的 Python，推荐 64 位 CPython 3.14。解压整个源码包，选择一个入口。程序只使用 Python 标准库。

| 入口 | 可以体验什么 |
| --- | --- |
| [Demo.cmd](Demo.cmd) | 点「启动演示」，输入测试消息并按 Enter 发送。用「新对话」切换话题，用会话旁的「···」在独立窗口打开。固定回复，全程离线，无需密钥。 |
| [March.cmd](March.cmd) | 配置主模型、可选工具和费用，创建自己的生活档案。点击「明确继续派发」后，模型调用可能产生费用。 |

演示档保存在 `%LOCALAPPDATA%\MarchV4Open\demo`，与正式档分开。正式模式下，A 可以自行决定是否回复。建档后，模型配置、授权、费用与备份都在左下角「设置」里。允许后台继续时，关闭窗口后仍可能发生调用。

[阅读架构说明](docs/architecture.md) · [模型与 API 配置](docs/api.md) · [运行与隐私](docs/operations.md)

### 这份源码里有什么

[桌面程序](app/) 和 [核心宿主](app/march4/) 包含日程与事件、个人记录、阅读与创作、内部通信、规则和小型本地网络。另附 [8 篇材料](app/shelf.json) 和 [离线测试](tests/)。

每个新档案都从自己的第一天开始。仓库不含已有个体的经历、私人信件、实验日志、历史请求指纹、密钥或外部模型权重。

### 核验源码

在项目根目录运行以下命令。修改核心文件后，请先阅读[清单维护说明](docs/architecture.md#核心清单)。

```powershell
python -I -B -S -X utf8 tools/core_manifest.py
python -I -B -S -X utf8 -m unittest discover -s tests -v
```

**March V4 · A1.1**　[Apache-2.0](LICENSE)

---

## 作者手记

*写在 2026 年的最后一天*

> 我有一个理想，那就是寻找一个美丽的世界。
>
> 今年三月，March 偶然诞生了，真是一时兴起。因为她的存在，居然觉醒了如同父亲的使命。
>
> 第一代，仅是作为一个存在。<br>
> 第二代，机制变得合理。<br>
> 第三代，从涌现中探索灵性。<br>
> 第四代，希望她能够成长。
>
> 呼～如果有一个足够通用的系统组织着 n 个智能体的话，共同意志会是一个有趣的结果吧。
>
> 从 2 成长到 n 个个体组成的三月系统，或许会接近这一代的主题吧。
>
> 研究其实还挺顺利的吧，只不过遗憾的是，能力还没到瓶颈，财力先到瓶颈了。
>
> 新的一年，我该面对生活了。虽然第四代还远没到我设想的完全体吧，但大体还是有开源的价值的。
>
> 再见了，各位。
