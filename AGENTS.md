# hqyl_desktop 项目指引

## 功能页负责人标签

- 功能页负责人按页面文件首次新增的 Git author 判定，后续修复、合并和版本更新不转移归属；已提交的重命名须追溯原文件。
- 公共页面头部统一显示负责人，源码启动和 PyInstaller 打包自动生成离线标签。新增页面沿用侧栏注册和 `HQYL.boot`，不要在页面中硬编码人员身份。
- 作者邮箱与工号规则只保存在维护机本地 Git 配置，生成文件 `frontend/assets/feature-owners.generated.js` 仅用于本地预览和员工包，勿提交到公开 Git。配置和校验见 `docs/feature-owners.md`。

## 最新代码的固定来源

- 本桌面项目的权威上游仓库是 **https://github.com/yyl152765/hqyl_desktop.git**，更新分支为 **main**。
- 用户要求“拉取最新代码”“同步/合并最新代码”或“更新后打包发版”时，必须从这个仓库获取并核对最新提交；不能仅凭本地版本号或父仓库的拉取结果判断桌面代码已是最新。
- 操作前先核对 `git rev-parse --show-toplevel`、`git remote -v` 和当前分支。本工作区 `D:\hqyl_project\hqyl_desktop` 属于父仓库 `D:\hqyl_project`；父仓库的 `origin` 指向 `yyl152765/hqyl_project.git`，它不是桌面项目的上述上游。
- 如果当前 Git 根目录是父仓库，应在独立桌面仓库检出中拉取，或从正确仓库获取源码后审查合入本目录。保留本地修复和内部依赖，不用上游旧实现整文件覆盖本地修复，也不为桌面更新改写父仓库的 `origin`。
- 只有独立桌面检出的 `origin` 已核对为上述仓库时，才使用 `git pull --ff-only origin main`。应记录实际仓库 URL、分支、上游提交 SHA 和合并差异，再据此测试、打包。
- 发布清单应区分独立桌面上游提交与父工作区提交，不将源码合入描述为未实际发生的 Git 合并提交。

## 本地工作保留

更新时保留已验证的 Lazada 受限账单流程、钉钉保存配置与操作人选择、国家店号简称匹配及其测试。无关的并行修改、个人配置和旧发布产物应保留；个人账号、Cookie、密钥与内部人员映射不得提交到公开仓库。

## 紫鸟开发与正式运行

- 开发阶段的店铺识别、页面探查、控件定位和下载验证统一使用 `ziniao-cli`，复用本机已授权的紫鸟环境；先确认真实页面与下载结果，再编写自动化逻辑。
- 桌面功能的正式运行统一使用紫鸟 WebDriver（`ziniaowebdriver`），优先复用本项目 `backend/core/ziniao_browser.py` 的账号、驱动与店铺生命周期管理。新流程不得把 `ziniao-cli`、CLI profile 或 ZClaw Bridge 作为员工运行时依赖。
- 开发探查与正式运行采用相同的业务范围、月份和文件完整性校验；CLI 实页验证不等于 WebDriver 运行验收，两者验证结果须分别记录。
- 店铺必须核对稳定 ID、名称和站点。保留国家店号简称的唯一匹配规则；重名、跨平台或跨站点不能猜选。账户凭证、Cookie、下载签名地址和真实账单样本仅保留本地，不写入公开代码、测试夹具或发布包。

## 安装包发布

### 员工完整版的数据库配置

- 沿用 1.0.23（`1f2a5cb`）的完整构建流程。广告充值库和 ERP SKU 库的连接配置由维护机单独保管，`scripts/build.ps1` 调用 `scripts/builtin_ads_database.py` 解析并校验两个授权资源，将其随员工完整版交付。发布其他业务修复时保留此行为。
- 完整构建可通过 `HQYL_ADS_DATABASE_RESOURCE` 和 `HQYL_ERP_SKU_DATABASE_RESOURCE` 指定仓库外的资源，默认从 `%LOCALAPPDATA%\HQYL\private-releases\current\` 解析。缺少任一资源时应补齐本机配置。常规发版保留资源校验、冻结程序数据库连接检查和全功能自检，勿使用 `-AllowMissingPrivateDatabases` 或 `-SkipLiveDatabaseCheck` 代替。
- 沿用 1.0.24（`dd544cb`）的广告充值白名单检查，优先使用真实局域网 IPv4，排除代理 TUN 虚拟地址。与数据库无关的修复保持此逻辑。
- 公开 Git、日志和验收文档只记录资源名称、包含状态和验证结果，连接值留在授权资源中。按实际安装包和当前渠道规则发布，如实标注内置配置。

### 员工完整版的 OSS 发布流程

用户要求桌面发版时，默认沿用 1.0.24 和 1.0.25 已验收的员工完整版发布流程。现有广告库和 ERP 库的配置来源、内置方式、白名单及校验逻辑按上节执行，与数据库无关的发版保留这些行为。数据库配置或交付方式的调整须由用户另行明确要求。

#### 已验收的入口与发布工具

- OSS 目标为 `oss://hq-middleground/自动化平台/`。使用中台现有上传授权，发布任务通过中台配置读取权限并校验 `upload_enabled`。
- 员工更新清单为 [latest.json](https://hrms.whhqyl.com.cn/desktop-updates/latest.json)，员工完整安装包入口为 [下载安装包](https://hrms.whhqyl.com.cn/desktop-updates/latest.json?download=1)。这两个地址沿用现有免登录方式，下载时跳转到限时 OSS 单对象链接。
- 本机 1.0.25 实际发布模板位于 `E:/hqyl_worktrees/desktop-recharge-principal-20261201/build/release_checks/publish_full_release.py`。它沿用了 1.0.24 的 `E:/hqyl_worktrees/desktop-builtin-ads-db-20261201/build/release_1.0.24_checks/publish_and_verify.py`。
- 模板复用 `D:/hqyl_worktrees/middleground-desktop-updates/deploy/desktop_updates/` 中的 `publisher_pod`、`RECEIVE`、`reader.py` 和 `write_release.py`，从当前 `hqyl-desktop-updates` 部署取得发布运行时与现有授权。使用显式 kubeconfig 和 `default` 命名空间，本机已验收 kubeconfig 位于 `E:/hqyl_hrms_project/k8s/k8s_hz.config`。
- 员工完整版使用模板自己的 `validate()` 核验内置资源及验收证据，并如实保留 `packaged_database_credential: true`。中台通用 `publish.py inventory()` 的适用条件是该字段为 `false`。员工完整版按上述已授权入口发布，勿为通过通用预检删除数据库资源、修改数据库配置或虚报字段。
- 这些模板、kubeconfig 和私有资源源文件由维护机保存，授权数据库资源按上节随员工完整版交付。公开 Git、日志和文档只记录资源名称、包含状态和校验结果，勿写入配置值、临时签名链接或真实业务样本。

#### 每次发版的执行顺序

1. 从权威桌面仓库最新 `main` 整合修复，完成版本更新、回归、提交和推送，核对远端 SHA 后再打包。使用已满足全部 Windows 依赖的完整构建环境，检查冻结程序和安装包中的运行依赖。
2. 在本次构建目录准备发布模板副本。更新 `ROOT`、`CHECKS`、`FOLDER`、`VERSION`、`PREVIOUS_VERSION`、预期源码提交、前后版本安装包 SHA-256、测试统计及验收证据断言。前版取当前线上清单，新版取本次已验收产物，并逐项复核历史模板中的版本、提交、哈希和测试数量。
3. 准备恰好四个文件，即 `HQYLAutomationSetup_<版本>.exe`、`HQYLAutomation_<版本>_BUILD_MANIFEST.json`、`SHA256.txt`、`latest.json`。运行模板的 `validate` 模式，核对源码及远端提交、干净工作树、full 构建、自检与回归结果、实际内置资源、文件大小和哈希。构建清单及上传文件应在此阶段定稿。
4. 运行模板的 `publish` 模式。使用当前中台部署的运行时创建带本次唯一标识的临时发布 Pod，备份线上 `latest.json`、`SHA256.txt` 和前版构建清单，并读回核对前版安装包，记录旧指针 SHA-256 防止并发覆盖。
5. 将四件传入临时发布目录并校验传输哈希。调用现有 `write_release.py`，先上传带版本号的安装包和构建清单并逐件读回核对，再更新 `SHA256.txt`，最后更新 `latest.json`。带版本号对象使用禁止覆盖保护，同名对象存在时要求哈希一致。
6. 保存 `oss-publication.json`，核对服务端四件哈希、版本和字节数。按本次唯一标识清理临时发布 Pod。若操作中断，先核对线上指针和各对象哈希。线上已是本版且四件相符时继续下载核验，仍为前版时按实际状态恢复发布。已有版本文件、备份和验收记录应保留。
7. 运行模板的 `verify` 模式，从上述员工免登录入口下载完整安装包到新的本地验收目录。要求 HTTP 下载成功、总字节数相符，且本地安装包、OSS 读回、员工下载文件三方 SHA-256 一致，同时用桌面更新客户端确认前版能检测到新版。
8. 保存 `public-verification.json`、实际下载文件和最终交付回执。上述检查通过后交付员工下载地址及本次 SHA-256。发布模板的 `all` 模式会顺序执行发布和下载核验，可在本地校验完成后使用。

1.0.25 的流程依据为模板同目录中的 `oss-publication.json` 和 `public-verification.json`。该次实际发布并下载了 110,406,064 字节，SHA-256 为 `109B9A089DEFDC3091E0B1D2DDFE7D1347629DEDB3B8C77F57FE7E560122DF5B`。这些数值仅用于核对历史发布。
