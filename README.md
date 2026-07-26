# Planning Skills

面向 Kimi CLI、Claude Code 和 Codex CLI 的三个独立 planning skills：

| 入口 | 目的 |
| --- | --- |
| `gen-idea` | 深度提问、探索方向并产出经过用户确认的 spec |
| `gen-plan` | 将明确的 spec 转成基于仓库事实的实施计划 |
| `superman` | 串联前两者，加入双阶段外部评审和 GO/NO-GO 门禁 |

`superman` 仍是 plan-only 工作流，不会直接修改业务代码。

## 使用

```text
Codex:      $gen-idea <想法>    $gen-plan <spec.md>    $superman <想法>
Claude:     /gen-idea <想法>    /gen-plan <spec.md>    /superman <想法>
Kimi Code:  /skill:gen-idea <想法>  /skill:gen-plan <spec.md>  /skill:superman <想法>
```

安装或升级全部入口：

```bash
python3 scripts/install.py --target all
```

## 致谢

设计借鉴了 [PolyArch/humanize 的 gen-idea 与 gen-plan](https://github.com/PolyArch/humanize/tree/main/commands)，以及 [SihaoLiu/skills 的 superman](https://github.com/SihaoLiu/skills/blob/main/superman/SKILL.md)。感谢这些工作流提供的启发；本项目是面向三个 CLI 的精简独立实现。
