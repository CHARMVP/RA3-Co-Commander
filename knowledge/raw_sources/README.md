# Raw Sources Archive（原始资料库）

本目录用于存放**未经二次加工**的外部公开资料索引、文字摘录与原始元数据，供后续整理正式知识库（`knowledge/vanilla_1.12/`）或战术技能（`skills/`）时溯源参考。

## 归档规范
- **不直接参与运行时加载**：`KnowledgeBase` 与 `SkillRouter` 不会扫描本目录，避免未清洗的原始文本污染 Prompt 预算或产生规则冲突。
- **必须标注 Reference**：每份归档文件顶部必须注明来源标题、作者/制作组、原始链接、抓取日期、目标游戏版本以及版权/引用边界。
- **仅存档公开文字信息与索引**：不随仓库打包第三方视频/音频文件；若原视频无外挂 CC 字幕（仅画面内嵌字幕/配音），需在归档中如实注明。

## 当前收录
- [bilibili_BV1264y1F7Pf_index.md](./bilibili_BV1264y1F7Pf_index.md) — B 站 32 集《红警3基础战术教学》合集原始文字信息与分集索引（配套元数据：[bilibili_BV1264y1F7Pf_meta.json](./bilibili_BV1264y1F7Pf_meta.json)）
