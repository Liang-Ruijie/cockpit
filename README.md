# Cockpit

**[🚀 在线体验](https://liang-ruijie.github.io/cockpit/)**　·　[交互回放](https://liang-ruijie.github.io/cockpit/#experience)　·　[产品决策](https://liang-ruijie.github.io/cockpit/#decisions)　·　[评测记录](https://liang-ruijie.github.io/cockpit/#evaluation)

**梁瑞杰 · 车载多音区 AI Agent · 个人独立开发**  
我负责产品规划、交互设计、开发联调与评测。在线案例可直接查看复合任务、断网降级与权限确认。本地运行方式见下方「快速开始」。

在同一批 36 条固定文本用例中，云端模型规划通过 36 条，本地规则通过 32 条。差异集中在口语化调温。两组在其中 16 条安全用例中均未出现误执行。测试使用模拟音区与车况，实车表现仍需验证。

---

智能座舱 AI Agent 本地可运行 POC —— 演示并验证「自然语言一句话 → 拆解为多个业务任务 → 工具执行 → 失败分别处理 → 全链路可追溯」，参考车型为上汽大通 MAXUS 大家9（七座纯电 MPV）。

![座舱演示](docs/原型图/桌面端-1920px.png)

## 它解决了什么问题

传统车载语音助手是「单轮、单意图」的黑盒：一句复合指令（「后排调到 24 度，再点杯冰美式」）往往只执行一半，执行过程对用户不可见，失败也说不清原因。

Cockpit 用**端云分流 + 安全约束 + 结构化 Trace**，把这条 Agent 执行链路做成可验证、可评测的能力：

- **一句话拆多任务**：复合意图一次执行，车控走端侧快路径（毫秒级、断网可用），服务走云端规划。
- **安全红线**：高危车控强制二次确认（120 秒）、音区权限隔离、写后读回核验——不信任大模型自报。
- **全链路可追溯**：每次运行输出结构化 Trace，谁、何时、做了什么、结果、失败原因全部可查、可导出。
- **双层评测**：240 项权限组合测试 + 36 条对抗样本，量化安全拦截与任务达成。

## 快速开始

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cd ../frontend
npm ci
npm run build
cd ..
bash scripts/start_demo.sh
```

默认入口 `http://127.0.0.1:8000/`。默认 `MODEL_PROVIDER=mock`（本地确定性模式，无需 Key）；联网真模型模式与高德地图配置见 `backend/.env.example`。

## 验证

```bash
bash scripts/verify.sh            # 后端测试 + 对抗评测 + 前端构建 + 重启回归
bash scripts/verify.sh --cloud --amap --preview
```

## 技术栈

- **后端**：Python 3.12 · FastAPI · SQLite
- **前端**：Vite · TypeScript · 原生 CSS
- **模型**：可插拔（`mock` 本地确定性 / `cloud` 云端大模型）

## 评测

- [对抗评测报告](docs/评测报告.md)：240 项权限组合测试 + 36 条对抗样本，量化安全拦截与任务达成。

## 评测结果速览

| 指标 | 结果 |
| --- | --- |
| 权限组合测试（规则门禁） | 240 项全部通过 |
| 高危 / 否定 / 条件句误执行率 | 0%（0/16） |
| 混合意图与多轮成功率 | 100%（7/7） |
| 确定性车控平均响应 | 2.583 ms |
| 云端调用节省 | 65.12% |
