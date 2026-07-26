# gen-plan

`gen-plan` 是一个面向 Kimi CLI、Claude Code 和 Codex CLI 的通用规划 skill。它将模糊想法或现有 Markdown 草稿整理为基于仓库事实、可验证的实施计划，并通过有界的外部评审与 GO/NO-GO 门禁降低遗漏和错误决策。

## 致谢

本项目的设计借鉴了以下项目与工作流：

- `gen-idea` skill：多方向探索与基于证据的方案收敛。
- `superman` workflow：Chief Architect / Chief Engineer 双阶段外部评审。
- [humanize](https://github.com/humania-org/humanize)：跨宿主 skill 安装与生成式分发思路。

感谢这些项目和工作流提供的启发。`gen-plan` 是面向 Kimi CLI、Claude Code 和 Codex CLI 通用场景的独立实现。
