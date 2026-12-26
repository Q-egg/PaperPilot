# 科研技能来源与许可

PaperPilot 以 UCL-ERL 的科研工作流为主要参考，将下列方法改写为面向现有 Agent 的短指令。所有表格输出都按本项目的 JSON 和 LaTeX 契约重新设计。论文证据来自用户项目，工具由本项目的 MCP 服务调度。未引入上游脚本、联网流程、数据集或自动引文插入。

下表按审阅的提交固定来源，保留原始版权与许可。意图消歧和需求改写还沿用了 PaperPilot 的既有规则与样本。

## [UCL-ERL/skills](https://github.com/UCL-ERL/skills/tree/2a98a75131f0db31aeda167407dd93e19dca4f2e)

| 上游技能 | 本地适配 |
| --- | --- |
| [venue-paper-outline](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/venue-paper-outline/SKILL.md) | `paper_outlining`、`cvpr_visual_evidence`、`iclr_evaluation_plan` |
| [paper-search-protocol](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/research/paper-search-protocol/SKILL.md) | `literature_search_strategy`、`search_scope_preservation` |
| [paper-draft-builder](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/paper-draft-builder/SKILL.md) | `evidence_based_writing`、`methodology_writing`、`evidence_gap` |
| [abstract-introduction-builder](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/abstract-introduction-builder/SKILL.md) | `abstract_writing`、`introduction_writing` |
| [related-work-positioning](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/related-work-positioning/SKILL.md) | `literature_synthesis` |
| [evidence-matrix-builder](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/research/evidence-matrix-builder/SKILL.md) | `literature_synthesis` |
| [citation-integrity-auditor](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/citation-integrity-auditor/SKILL.md) | `claim_evidence_review`、`citation_traceability` |
| [limitations-failure-case-auditor](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/limitations-failure-case-auditor/SKILL.md) | `conclusion_writing`、`experimental_rigor` |
| [benchmark-audit](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/evaluation/benchmark-audit/SKILL.md) | `experiment_reporting`、`experimental_rigor`、`iclr_evaluation_plan` |
| [experiment-provenance-auditor](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/evaluation/experiment-provenance-auditor/SKILL.md) | `metric_alignment`、`figure_interpretation` |
| [scientific-figure-director](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/figures/scientific-figure-director/SKILL.md) | `figure_planning`、`chart_selection`、`scientific_diagram` |
| [scientific-writing-editor](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/scientific-writing-editor/SKILL.md) | `minimal_revision`、`chinese_terminology` |
| [manuscript-structure-auditor](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/skills/writing/manuscript-structure-auditor/SKILL.md) | `paper_outlining`、`conclusion_writing` |

[原始许可](https://github.com/UCL-ERL/skills/blob/2a98a75131f0db31aeda167407dd93e19dca4f2e/LICENSE)

```text
MIT License

Copyright (c) 2026 ERL Lab contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## [K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills/tree/e4e38c16181e688f379e7fbe287a9fae882b447d)

| 上游技能 | 本地适配 |
| --- | --- |
| [scientific-writing](https://github.com/K-Dense-AI/scientific-agent-skills/blob/e4e38c16181e688f379e7fbe287a9fae882b447d/skills/scientific-writing/SKILL.md) | `evidence_based_writing`、`experiment_reporting` |
| [peer-review](https://github.com/K-Dense-AI/scientific-agent-skills/blob/e4e38c16181e688f379e7fbe287a9fae882b447d/skills/peer-review/SKILL.md) | `claim_evidence_review`、`experimental_rigor` |
| [scientific-visualization](https://github.com/K-Dense-AI/scientific-agent-skills/blob/e4e38c16181e688f379e7fbe287a9fae882b447d/skills/scientific-visualization/SKILL.md) | `chart_selection`、`scientific_diagram` |

[原始许可](https://github.com/K-Dense-AI/scientific-agent-skills/blob/e4e38c16181e688f379e7fbe287a9fae882b447d/LICENSE.md)

```text
MIT License

Copyright (c) 2025 K-Dense Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## [JLSteenwyk/iris](https://github.com/JLSteenwyk/iris/tree/06a7b6da31a7da40974871f6b6a1f0f5c1f01048)

| 上游技能 | 本地适配 |
| --- | --- |
| [verify-evidence](https://github.com/JLSteenwyk/iris/blob/06a7b6da31a7da40974871f6b6a1f0f5c1f01048/skills/verify-evidence/SKILL.md) | `metric_alignment`、`figure_interpretation` |

[原始许可](https://github.com/JLSteenwyk/iris/blob/06a7b6da31a7da40974871f6b6a1f0f5c1f01048/LICENSE)

```text
MIT License

Copyright (c) 2026 Jacob L. Steenwyk

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## [Luzianstz/paper-writing-codex-skill](https://github.com/Luzianstz/paper-writing-codex-skill/tree/d506f76c2fbadc77abd57f9efdd63a0c15a20b9b)

| 上游技能 | 本地适配 |
| --- | --- |
| [paper-writing-codex-skill](https://github.com/Luzianstz/paper-writing-codex-skill/blob/d506f76c2fbadc77abd57f9efdd63a0c15a20b9b/SKILL.md) | `minimal_revision` |

[原始许可](https://github.com/Luzianstz/paper-writing-codex-skill/blob/d506f76c2fbadc77abd57f9efdd63a0c15a20b9b/LICENSE)

```text
MIT License

Copyright (c) 2026 paper-writing-codex-skill contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## [microsoft/ResearchStudio](https://github.com/microsoft/ResearchStudio/tree/e1aa159942687f5828b935eace36c02fb64ad7f3)

| 上游技能 | 本地适配 |
| --- | --- |
| [paper_search](https://github.com/microsoft/ResearchStudio/blob/e1aa159942687f5828b935eace36c02fb64ad7f3/ResearchStudio-Idea/skills/paper_search/SKILL.md) | `literature_search_strategy` |

[原始许可](https://github.com/microsoft/ResearchStudio/blob/e1aa159942687f5828b935eace36c02fb64ad7f3/LICENSE)

```text
MIT License

Copyright (c) 2026 Happy

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## [EvoClaw/amplify](https://github.com/EvoClaw/amplify/tree/f8cafd9354ebe366b1d54bd326a69ee22a40cb47)

| 上游技能 | 本地适配 |
| --- | --- |
| [claim-evidence-alignment](https://github.com/EvoClaw/amplify/blob/f8cafd9354ebe366b1d54bd326a69ee22a40cb47/skills/claim-evidence-alignment/SKILL.md) | `paper_outlining`、`evidence_based_writing` |

[原始许可](https://github.com/EvoClaw/amplify/blob/f8cafd9354ebe366b1d54bd326a69ee22a40cb47/LICENSE)

```text
MIT License

Copyright (c) 2026 Yanlin Zhang

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
