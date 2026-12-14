# HKUST-ELPA

香港科技大学及香港科技大学（广州）学生维护的非官方 ELPA 口语备考网站。本仓库是唯一的源码与构建入口；生成的静态文件发布到 [HKUST-ELPA.github.io](https://github.com/HKUST-ELPA/HKUST-ELPA.github.io)，供 [GitHub Pages](https://hkust-elpa.github.io/) 和 [Vercel](https://hkust-elpa.vercel.app/) 部署。

[![Website validation](https://github.com/HKUST-ELPA/HKUST-ELPA/actions/workflows/validate.yml/badge.svg)](https://github.com/HKUST-ELPA/HKUST-ELPA/actions/workflows/validate.yml) [![Build and publish](https://github.com/HKUST-ELPA/HKUST-ELPA/actions/workflows/deploy.yml/badge.svg)](https://github.com/HKUST-ELPA/HKUST-ELPA/actions/workflows/deploy.yml)

![考试指南、抽题计时、笔记进度与考题分享演示](./assets/demos/feature-grid.gif)

## 功能

- **考试指南**：查阅常规 ELPA、Fast Track 流程与学生备考经验。
- **题库练习**：按校区、考试类型、场次和学习状态筛选，使用 Pagefind 搜索题目及小问，随机抽题并计时。
- **学习记录**：在本地浏览器保存掌握状态与笔记，支持备份和恢复；更换设备或域名时请先备份。
- **社区投稿**：通过 Cloudflare Worker 提交考题及可选备考经验，经对应校区和考试类型的审核 Team 审核后收录。

网站不代表学校官方立场；考试安排与要求以学校当期通知为准。投稿请勿包含姓名、学号或联系方式。

## 本地开发与测试

需要 Python 3.10+（首次运行先执行 `python -m pip install -r requirements.txt`），运行 JavaScript 测试需要 Node.js 22+。Windows 可用 `py -3` 替代 `python`。

```sh
# 本地预览（默认 http://127.0.0.1:8765/）
python preview.py

# 构建静态站点到 _site/
python preview.py --build-only

# 运行测试
node --test
python -m unittest discover -s tests -p 'test_*.py'
```

界面改动可安装 [requirements-dev.txt](requirements-dev.txt) 并执行 `python -m playwright install --with-deps chromium webkit` 安装浏览器后运行 `python tests/browser_smoke.py`。

## 构建与发布

- **Source**（本仓库）维护页面、四领域题库（`GZ-R` / `GZ-F` / `HK-R` / `HK-F`）、投稿审核和唯一生产构建。
- **Published**（`HKUST-ELPA/HKUST-ELPA.github.io`）仅保存构建产物，切勿直接编辑；GitHub Pages 与 Vercel 直接部署其 `main` 分支，不重复构建。
- Actions 通过同一 GitHub App 的短期安装 token 分别处理投稿创建、审核入库与跨仓库发布，凭据均保存在 Secrets 中。静态文件无变化时不产生新提交，`build-info.json` 记录对应的源码提交与构建运行。

## 文档与参与

- [question-bank/README.md](question-bank/README.md)：题库结构、四领域分类与来源说明
- [question-bank/MODERATION.md](question-bank/MODERATION.md)：投稿审核流程与权限边界
- [worker/README.md](worker/README.md)：Cloudflare Worker 接口与安全配置
- [PUBLISHED_README.md](PUBLISHED_README.md)：Published 仓库 `README.md` 模板

欢迎通过 [Issues](https://github.com/HKUST-ELPA/HKUST-ELPA/issues) 反馈问题，或通过 [Pull Requests](https://github.com/HKUST-ELPA/HKUST-ELPA/pulls) 参与共建。
