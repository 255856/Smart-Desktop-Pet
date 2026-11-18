# Live2D 演示页

[在线演示](https://255856.github.io/Smart-Desktop-Pet/)提供 Live2D、浏览器离线聊天与独立养成模拟。模拟记录保存在浏览器，不代表桌面端真实执行。

联网聊天先启动桌宠，再打开本地控制台的 `http://127.0.0.1:8766/demo/`。控制台端口改变时使用实际地址的 `/demo/`。在线页面的“连接本机桌宠”可以填写本地入口并跳转；页面不跨域访问桌宠。

本地页面发送当前消息，由桌面进程的 LangChain 服务管理历史、状态快照、工具、预算和结果反馈。回复、工具结果、确认、错误与结束事件逐步显示；停止按钮或关闭页面会取消请求。断线不自动重提已执行的操作。危险操作需要在桌面聊天窗口确认。联网时状态条显示服务器快照，浏览器模拟工具和独立主动请求停用。

模型账号在桌宠控制台配置。浏览器不接收模型密钥；旧版 `llm_cfg` 浏览器配置会被自动删除且不上传。

## 模型与离线使用

页面使用 PIXI、Cubism Core 和 pixi-live2d-display。准备自己有权使用的 Cubism 4 模型，在页面加载对应的 `.model3.json`。模型、贴图、动作和上游 SDK 按各自许可证使用，不随本项目 MIT 许可重新授权。

只需静态渲染或模型挂载时：

```powershell
python docs/demo/serve.py --port 8765
python docs/demo/serve.py --port 8765 --model-dir E:/my-models
```

访问 `http://127.0.0.1:8765/`；此静态服务不提供真实聊天。`/models/` 为只读模型挂载，不转发聊天请求。

自定义模型登记参考 `custom-models.example.js`。GitHub Pages 工作流复制页面、`core.js`、`local-chat.js`、`live2d-demo.js` 和 vendor，模型从已有发布分支装配，避免将私有本机模型提交到源码仓库。

## 开发验证

```powershell
node --test tests/demo/*.test.js
npm --prefix tests/browser test
```

纯数值逻辑在 `core.js`，事件客户端在 `local-chat.js`。联网传输测试直接引用客户端，不复制模型协议解析器或 Agent 循环。
