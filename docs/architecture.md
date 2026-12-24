# TermFlow 架构

> Status: active | Authority: mixed (Part I user-approved; Part II ai-derived)

## Part I: User Design

*Persistent owner intent (`Authority: user-approved`). Never silently overwrite, dilute, or drop these boundaries.*

- **A 权威所有权**：Computer A 持有本地私有 `tmux` server/session、权威终端 `rows/cols` 与主动出站 WSS Bridge；CLI 退出、客户端关闭或 B 断线绝不终止 `tmux` 会话，C 不能改写 A 的终端尺寸。
- **B 无状态终端中继**：Control Plane B 为单 worker 进程，SQLite 仅保存身份、token 哈希与不含正文的审计元数据；终端输入、输出、屏幕快照与重连缓冲不持久化。
- **核心与插件单向解耦**：Agent Broker 作为 `BFeaturePlugin` 一等插件接入 B，核心层禁止静态或动态导入 `plugins.agent_broker` 或硬编码具体运行时；Agent 必须经由 B 的 MCP 鉴权与审批流访问终端，不能绕过协议接触 A 的 `tmux` socket。
- **客户端协议独立**：Web C 与原生 Tauri 客户端共用公开 HTTP/WebSocket/SSE 契约与生成 DTO，不读取 B 数据库。

## Part II: AI-Derived Implementation

*Replaceable implementation layer (`Authority: ai-derived`) serving Part I.*

### 心智模型

一次 `termflow login` 注册一个 Computer。一个 `termflow new` 创建一个 Term；每个 Term
有自己的 UUID、私有状态目录、tmux socket、tmux server、受管理 Session 和 Bridge
进程。同一 Computer 可以同时运行多个 Term；它们互不共享 socket、Bridge 凭据或重连
状态。Term 下面是 tmux 原生的 Window 和 Pane。

```text
Computer A                              B Docker
┌──────────────────────────────┐       ┌────────────────────────────┐
│ 本地 tmux client             │       │ B：FastAPI 单 worker       │
│ 私有 tmux server/session     │ WSS   │ 身份/元数据 SQLite         │
│ control-mode + 远程 client PTY├─────▶│ 在线路由/终端转发仅内存    │
│ 每 Term 一个主动 Bridge      │       │ Web C：独立 Vue SPA        │
└──────────────────────────────┘       │ Agent Broker 插件 (可选)   │
                                       └─────────────┬──────────────┘
                                                     │ HTTP/WS/SSE
                                            浏览器 / 桌面 / 移动原生客户端 (Tauri)
```

### 连接所有权

Bridge 主动建立并长期维护到 B 的一条 WSS，这让 NAT 后面的电脑无需开放端口。CLI 只负责
登录 Computer，以及创建、附着、诊断和停止本地 Term；CLI 退出或 tmux client detach
都不会终止 Bridge 或 tmux server。B 重启或网络中断后，每个 Bridge 独立退避重连，并
重新上报完整拓扑。B/C 断开时 Term 和其中的 Pane 继续运行。

Web C 看到的不是 B 拼装的 Pane 文本，而是 A 在 PTY 中附着的真实 tmux client 输出，
因此状态栏、边框、Window 切换、copy mode 和前缀键都由 tmux 自己绘制。Web C 是协议
独立的 C；它与 B 放进同一 Docker 镜像只是部署选择。这个镜像的 runtime 只提供 B 的
HTTP/WS 进程和 Web 静态文件，A、Tauri 工程以及构建工具不在镜像里。

部署网络的角色也保持分离：B 的普通 default bridge 承载宿主机发布的 Web/API 端口，
以及同机 Docker A 的出站连接；A 是客户端，主动向 B 建立 WebSocket/WSS，不是 B 的
网关，也不需要向外开放端口。OpenCode 不加入这个 default bridge，只通过
`agent_internal` 访问 B；live provider path 另挂一条独立的普通 bridge
`provider_uplink` 直连 provider，不使用过滤代理（运行时出网边界与接受的残余风险见
[安全与隐私](security.md#运行时出网边界)）。把 B 的 default bridge 标成
`internal: true` 会切断该 host-publish 路径，因此不能用它代替 capability 网络的隔离。

### 尺寸与显示

终端 rows/cols 以 A 权威尺寸为准：优先最近活动的本地 tmux client，没有本地 client 时
使用 A 最后观察值，再兜底 80×24。C 不能改变 A 的 rows/cols。网页上的 50%、75%、
100%、适应窗口、手机双指缩放、拖动和聚焦 Pane 都只改变 C 的 viewport；显式“tmux
zoom”动作才会改变真实 Session 布局。

### B 的边界

B 是单 worker：在线连接、Pane 拓扑、远程 terminal owner 和订阅队列都在进程内存中，因此不得横向启动
多个 worker。SQLite 只保存 Installation、Instance、token 哈希、一次性注册码状态与
不含正文的审计元数据。终端输入、输出、屏幕快照和短期重连缓冲不持久化。

多 A 并不要求 Kafka。只有未来 B 需要多副本、跨进程路由时，才应在抽象边界后评估
NATS、Kafka 或其他外部消息系统。

### 客户端与 Agent Broker 插件

Web C 与原生 Tauri 客户端（Windows、Linux、macOS、Android、iOS Simulator）共用
`@termflow/client-contracts`（由 `packages/protocol` 与后端公开模型代码生成）、
`@termflow/client-core` 和 `@termflow/client-ui`，统一通过公开 HTTP/WebSocket/SSE
契约与 B 通信，不读取 B 数据库。原生客户端通过系统浏览器的 OAuth/PKCE + DPoP 授权，
并将网络传输和令牌签名收口在 Rust 层。

Agent Broker 作为控制面一等插件（`plugins/agent_broker/`）经 `BFeaturePlugin` 接口接入 B，
与核心终端转发、认证、设备管理和持久化严格单向解耦：核心层不反向导入 `plugins.agent_broker`，
也不硬编码具体运行时；OpenCode 仅作为 `AgentRuntimeBackend` 的参考实现运行在插件层。
C 向 B 提交的 Agent 输入始终是普通文本；键盘、粘贴或输入法都是客户端本地输入方式，音频不进入
C→B 协议。Agent 运行时必须经过 B 的 MCP 鉴权、审批流与审计边界，不能绕过协议直接接触 A 的
tmux socket（详见 [Agent Broker 架构与契约](agent-broker.md)）。
