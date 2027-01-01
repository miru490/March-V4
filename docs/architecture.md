# March V4 的双主体架构

[回到前言](../README.md) · [模型与 API 配置](api.md) · [运行与隐私](operations.md)

## 半页草稿，两个决定

沿用前言后的例子。今晚，A 保存草稿，并选择明早九点再来。程序要记住两件独立的事，一件是已经写下的文字，另一件是 A 选择的时间。

1. **今晚写下什么**　[papers.py](../app/papers.py) 保存草稿版本及其来源。A 改写时可以保留旧版，也可以另存副本。读取材料和改作材料分别核对权限。
2. **什么时候再来**　[host.py](../app/march4/host.py) 记录 A 选择的时点。A 也能选择等待或暂停。B 的时钟独立运行。若两者都没有到期安排或获准提醒，后台可以保持安静。
3. **明早做什么**　时点到了，后台重新核对服务状态、权限和可用额度。A 获得新一轮机会后，可以主动查阅草稿。昨晚的预约只确定时间，具体行动留到这一轮决定。

同一个档案把这些决定串起来。停止服务再打开窗口，已经保存的草稿、日程和行动记录仍在。恢复派发前，程序不会替暂停期间补写经历。

## 成长如何留下痕迹

个体可以给读过的材料留批注，根据后来的观察修改规则，或把作品改成另一个版本。小型本地网络还可以在明确启用学习后，对照一次试算和独立观察到的结果，更新并另存版本。没有收到回答时，程序不会擅自把沉默当作反馈。这个过程不修改外部大模型的权重。

## 两个个体怎样共处

A 和 B 共用一台机器。后台按身份检查每次读取和写入，双方通过获准的内部通道交换短笺。访客私聊只投给 A。单独保存的初始信则可以分别授权给 A、B，由各自决定是否查阅。

这份实现仍按 A、B 两个身份组织。[建档](../app/archive05.py)、[通信](../app/correspond.py) 和 [经费计算](../app/resources.py) 都有针对两人的规则。要从 2 扩展到 n，还需要重新设计身份登记、通信授权和资源分配。前言中的「共同意志」是希望继续探索的问题。

## 入口和进程

| 文件 | 作用 |
| --- | --- |
| [window.py](../app/window.py) | Tk 桌面窗口。选择运行模式、管理授权、投递和查看回信 |
| [api_page.py](../app/api_page.py) · [api_client.py](../app/api_client.py) | 两个通道的编辑、保存和异步测试，启停操作与配置写入互斥 |
| [api_settings.py](../app/api_settings.py) | 当前用户的加密配置、地址绑定及版本核对 |
| [api_probe.py](../app/api_probe.py) · [api_transport.py](../app/api_transport.py) | 单次模型列表请求与共用 HTTPS 连接逻辑 |
| [desk.py](../app/desk.py) | 启停、服务独占锁、启动确认、运行面板和归档核查 |
| [engine.py](../app/engine.py) | 检查到场资格、组包、预留、派送和提交结果 |
| [connector.py](../app/connector.py) | 正式模式的单次 HTTPS 请求进程。核对原号、额度、权限和时限后才提交 |
| [demo_adapter.py](../app/demo_adapter.py) | 在独立的演示档中用固定规则模拟回执 |
| [release.py](../app/release.py) | 本版的存储空间、模型标识和档案类型约束 |

窗口和后台可以分别存在。使用「明确继续派发」时，窗口会确认后台取得服务锁和进程登记，才允许其继续。正式模式在独立的连接器进程中调用外部服务，宿主进程禁用直接网络访问。

正式服务启动时读取配置摘要。组包和回执核对使用同一模型标识，预留记录绑定通道、配置版本和目标。请求进程在提交前复核目标。探测进程只接收本次配置测试所需的字段，通过标准输入获取临时密钥，不读取生活档案。

## 共用的会话记录

窗口和主体各自使用一组接口。修改气泡、排版或快捷键时，保留下列数据和权限约定即可。

- [桌面客户端](../app/chatview.py) 通过 [localmail.py](../app/localmail.py) 列会话、投递消息和展示记录。切换窗口不会改变在途回信的归属。
- [transcript.py](../app/transcript.py) 将既有来信、即时回复和主动消息按提交顺序排成同一份记录。目录统计不消耗展示回执，只有打开对应会话才会标记展示。
- [dialogue.py](../app/dialogue.py) 向 A 提供 `chat_list`、`chat_read` 和 `chat_find`。默认取最近 8 条，单页最多 24 条，受本轮字节预算约束。把返回的 `next` 传作 `before` 可以向前翻页。
- A 可以用 `chat_open` 开新对话并发出第一条消息，也可以在选定的对话里用 `chat_send` 继续发言。`reply_to` 可指向本轮查到且已经签收的访客消息。每轮最多一次对客发送。阅读记录不会代替签收。
- 来信触发的轮次仅可查本对话。A 在其他独立机会里可以选择对话，不能将不同会话的正文混在同一轮。个人材料、内部短笺和外部工具结果仍须遵守各自的来源限制。

## 一次访客通信

1. [localmail.py](../app/localmail.py) 校验本机访客、聊天授权和投递号，把信交给 [events.py](../app/march4/events.py)。重复提交同一投递号不会创建第二封信。
2. [host.py](../app/march4/host.py) 和 [reentry.py](../app/march4/reentry.py) 结合个人时钟、日程、获准提醒和上次处理记录判断谁有新的机会。正式档中，投信本身不会开启服务或强制一个人到场。
3. [session.py](../app/march4/session.py) 和 [wire.py](../app/march4/wire.py) 完成一轮中的多帧查询与选择。[bridge.py](../app/bridge.py) 将本轮可见内容组装为请求。
4. [inbox.py](../app/march4/inbox.py) 核对原件是否已按号读取。[capsule.py](../app/capsule.py) 和 [authority.py](../app/authority.py) 检查是否混入其他来源、权限是否仍有效。同一访客的空标题目录不构成正文阅读凭据。
5. 直接回信时，签收与回信在同一提交中核验。A 也可以只签收，再在后续独立机会里选择引用原信回复。聊天窗口第一次实际展示回信时记下展示回执。如果一轮失败，后续独立来信仍须具有自己的触发依据。

## 其他模块

| 领域 | 主要实现 |
| --- | --- |
| 个人时钟、预约与事件条件 | `tempo.py`、`march4/agenda.py`、`march4/conditions.py` |
| 私人记录、材料与稿件 | `personal.py`、`papers.py`、`march4/materials.py` |
| 内部通信、授权与撤回 | `correspond.py`、`march4/controls.py` |
| 规则与观察任务 | `automata.py`、`march4/rules.py`、`march4/watch.py` |
| 本地网络版本、预测与反馈 | `tinygraph.py`、`net_mesh.py`、`net_types.py`、`net_updater.py` |
| 模型请求与计量回执 | `channels.py`、`connector.py` |
| 资金、个人预算与预留 | `resources.py`、`r1.py`、`march4/ledger.py` |
| 身份登记与快照 | `archive05.py`、`march4/store.py`、`march4/archive.py` |

工具与主模型采用各自的计量与预留。交出工具问题前，宿主先核实是否有时间和原币额度接回结果。计算费用和采用模型行动分开处理。可以验证用量的截断回执只用于记账。

## 核心清单

`app/CANDIDATE.json` 记录 `app/march4` 内每个 Python 文件的 SHA-256 摘要。[bridge.py](../app/bridge.py) 保存清单自身的摘要。启动时会校验目录中的文件名与内容，增删文件、编辑源码和转换换行都可能影响结果。这是同版一致性检查，不能证明代码作者身份。

修改核心后，请先检查差异，再从仓库根目录运行以下命令。

```powershell
python -I -B -S -X utf8 tools/core_manifest.py --update
python -I -B -S -X utf8 tools/core_manifest.py
python -I -B -S -X utf8 -m unittest discover -s tests -v
```

一起审阅并提交核心代码、清单和 `bridge.py` 的对应变更。保留根目录内的 `.gitattributes`，以免跨平台检出改变字节。程序启动时不会自动重写清单。

## 数据与测试

[离线测试](../tests/) 使用独立临时目录和新生成的合成身份。测试样例不依赖既往对话、实验记录或已安装的其他程序。演示适配器仅访问传给它的公开帧。

如需修改会影响持久化的协议或数据结构，请对版本绑定和迁移方式做明确设计。不要通过改写档案标识来让不同版本接管同一目录。