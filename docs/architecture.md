# 从一封信读懂程序

[返回首页](../README.md) · [运行与隐私](operations.md)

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

## 一次访客通信

1. [localmail.py](../app/localmail.py) 校验本机访客、聊天授权和投递号，把信交给 [events.py](../app/march4/events.py)。重复提交同一投递号不会创建第二封信。
2. [host.py](../app/march4/host.py) 和 [reentry.py](../app/march4/reentry.py) 结合个人时钟、日程、获准提醒和上次处理记录判断谁有新的机会。正式档中，投信本身不会开启服务或强制一个人到场。
3. [session.py](../app/march4/session.py) 和 [wire.py](../app/march4/wire.py) 完成一轮中的多帧查询与选择。[bridge.py](../app/bridge.py) 将本轮可见内容组装为请求。
4. [inbox.py](../app/march4/inbox.py) 核对原件是否已按号读取。[capsule.py](../app/capsule.py) 和 [authority.py](../app/authority.py) 检查是否混入其他来源、权限是否仍有效。同一访客的空标题目录不构成正文阅读凭据。
5. 签收与回信在同一提交中核验。聊天窗口第一次实际展示回信时记下展示回执。如果一轮失败，后续独立来信仍须具有自己的触发依据。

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