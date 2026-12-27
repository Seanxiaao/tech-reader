# M1 weekend 3 设计：部署到 AWS

状态：已确认（2026-12-26），代码待上线。PRD 已定：EC2 t4g.micro（us-west-2）、CDK（Python）、SSM 登录、不开放 SSH、Tailscale 访问、每日快照、每月 15 美元预算提醒。

## 1. 整体结构

```
Mac / iPhone ──Tailscale（加密）──► EC2 t4g.micro，Ubuntu 24.04
                                     ├─ tailscaled：提供 https://reader.<你的 tailnet>.ts.net
                                     ├─ 容器 web：reader serve，只监听本机 8000 端口
                                     ├─ 容器 worker：reader worker，按计划抓取
                                     └─ /data：独立数据盘（数据库、原始网页、图片）
                                              └─ 每天自动快照，保留 14 天
```

- **没有任何对外开放的端口。** 安全组不允许入站连接，Tailscale 从服务器主动向外建立连接。
- **服务器可以随时重建。** 数据和 Tailscale 身份都在独立数据盘上，换服务器时把盘挂过去即可。
- **两个容器用同一个镜像**，由 docker compose 管理，崩溃或重启后自动恢复。

## 2. AWS 资源（`infra/`，CDK Python）

| 资源 | 设置 |
|---|---|
| VPC | 新建，一个公有子网，不用 NAT 网关（每月要 30 多美元） |
| EC2 | t4g.micro（ARM，1 GB 内存），另加 1 GB swap，系统安全更新自动安装 |
| 系统盘 | 8 GB gp3，加密 |
| 数据盘 | 10 GB gp3，加密，删除 stack 时保留 |
| 安全组 | 入站全部关闭 |
| IAM role | 只有 SSM 登录需要的权限；Bedrock 等第二阶段用到再加 |
| 元数据服务 | 强制 IMDSv2，且容器访问不到，避免导入的网页借此拿到 AWS 凭证 |
| 快照（DLM） | 每天一次，保留 14 份 |
| 预算（AWS Budgets） | 每月 15 美元；预计超支或实际达到 80% 时发邮件 |

1 GB 内存够用：在本机对全部 229 篇重新提取，峰值约 230 MB。

**AWS 配置不进仓库。** 仓库是公开的，所以：

- 账号 ID、邮箱、实例 ID、Tailscale 域名都不写进代码。邮箱放在本机的 `infra/.env`，不提交；其余在运行时从 AWS 查询。
- `.gitignore` 排除 `.env`、`cdk.out/`、`cdk.context.json` 等会带账号信息的文件。
- 提交前的 git hook 和 GitHub 检查都会扫描密钥和账号 ID，发现就拦下。

## 3. 费用

单价来自 AWS 官方价格数据（us-west-2，2026-12-25 查询），按每月 730 小时计算：

| 项目 | 每月 |
|---|---|
| EC2 t4g.micro，$0.0084/小时 | $6.13 |
| 公网 IPv4，$0.005/小时 | $3.65 |
| 硬盘 18 GB，$0.08/GB | $1.44 |
| 快照，$0.05/GB，只存变化部分（估算 1–3 GB） | $0.05–0.15 |
| Tailscale 个人版 | $0 |
| **合计** | **约 $11.4**（不含税和流量） |

公网 IPv4 省不掉：抓取要访问只支持 IPv4 的网站，而 NAT 网关更贵。

## 4. 访问和安全

- **HTTPS：** 用 `tailscale serve` 自动申请证书。以后安装成 PWA 需要 HTTPS。
- **谁能访问：** 只有登录你 Tailscale 账号的设备。应用本身仍然没有登录页。
- **应用检查：** `READER_ALLOWED_HOSTS` 设成 Tailscale 域名，其他域名的请求会被拒绝。
- **加入 Tailscale：** 第一次由你通过 SSM 登录服务器，运行 `tailscale up` 并点开登录链接。这样不需要保存任何密钥。之后在控制台关闭这台机器的密钥过期。

## 5. 发布

```
合并到 main → GitHub Actions 跑测试 → 构建 ARM 镜像 → 推送到 GHCR
→ 等你在 GitHub 上批准 → CDK 更新 AWS → 通过 SSM 让服务器拉取新镜像并重启 → 检查 /api/counts
```

- 镜像按 commit 编号，回滚就是 `infra/deploy.sh <旧 commit>`。
- 镜像里只有代码，没有数据和密钥。
- GitHub 里不保存 AWS 密钥，只存账号 ID（加密的 environment secret）。部署身份只认本仓库的 `production` 环境，只能改 `TechReader` 这一套资源，不能给自己加权限。
- 身份和费用提醒在另一套 `TechReaderAccount` 里，只从 Mac 部署一次：`infra/stack.sh deploy account`。

## 6. 上线步骤

1. **先用空数据库在服务器上抓一次全部 23 个来源。** 网站可能会拦截云服务器的 IP，要在迁移前知道。和本机结果逐个来源对比，有问题先和你商量。
2. **迁移数据：** 停掉本机的 reader，备份数据库，把约 380 MB 数据通过 Tailscale 传到服务器。
3. **核对：** 文章、图片、高亮、事件的数量两边一致，`integrity_check` 通过。
4. **恢复演练：** 从一份快照恢复出新盘，确认能打开。没有演练过的备份不算备份。
5. **重启演练：** 重启服务器，确认所有服务自动恢复。

## 7. 你需要准备的

这些涉及账号和付款，要你自己操作：

1. 个人 AWS 账号，给 root 开启 MFA。
2. 在本机配置 AWS 登录。目前这台 Mac 上没有任何 AWS 配置。
3. 注册 Tailscale，在 Mac 和 iPhone 上安装并登录，在控制台启用 MagicDNS 和 HTTPS。

## 8. 这次不做

- 来源健康度页面、安装成 PWA：PRD 放在 M2。
- 全量导出（JSON + Markdown）：PRD 第 11 节要求支持，但没有指定阶段，建议和 M2 的 Obsidian 导出一起做。
- 异地备份、高可用：单人使用，不值得。

## 9. 已决定（2026-12-26）

1. **HTTPS：** 启用。证书记录是公开的，别人能查到 `reader.<tailnet>.ts.net` 这个名字，但访问不了。
2. **发布：** 走 CI/CD（2026-12-26 改，原来是在 Mac 上手动运行）。合并到 main 后，GitHub Actions 测试、构建镜像，等 Ye 在 GitHub 上批准，再用 CDK 更新 AWS 并发布程序。GitHub 用 OIDC 换取短期身份，不保存 AWS 密钥。
3. **镜像：** 公开放在 GHCR，里面只有代码。
4. **数据正本：** 上线后以服务器为准，本机数据只作备份和测试，两边不同步。
5. **标题去重：** 标题规范化后完全相同、来源不同、发布时间相差 7 天以内才算重复，手动导入不受限制。不用相似度：现有 229 篇里相似度 ≥ 0.85 的 5 对全是误判，例如同一篇文章的上下两部分。
