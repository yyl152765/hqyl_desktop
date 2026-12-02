# 功能页负责人

功能页右上角显示“负责人 · 工号 …”，归属取页面文件在完整 Git 历史中首次新增的 **author**，不是最近修改人或提交执行人。已提交或已暂存的文件重命名会追溯原文件；复制模板新增页面按新页面作者归属；日常修复、版本更新不会转移负责人。工作台、设置页不显示业务负责人。

尚未提交的新页面暂按本检出的 `user.email` 生成，首次提交后改用实际首位作者。新增页面仍需按现有方式注册到公共侧栏并调用 `HQYL.boot`。

## 维护机配置

身份与工号的对应规则保存在独立桌面仓库的 **本地 Git 配置**，不要写入公开源码、文档或日志。每台维护机构建前配置一次：

```powershell
git config --local hqyl.ownerPrimaryEmail "<本人历史提交的邮箱>"
git config --local hqyl.ownerPrimaryId "<本人工号>"
git config --local hqyl.ownerOtherId "<其他作者工号>"
```

本人有多个经核实的历史邮箱时，用 `git config --local --add hqyl.ownerPrimaryEmail "<其他本人邮箱>"` 补充。后续提交须使用正确的仓库本地 `user.email`；不要把同事的邮箱加为本人。显示名称可在本地 `user.name` 中包含工号，不改写已发布的历史。

源码启动和 PyInstaller 打包会自动生成 `frontend/assets/feature-owners.generated.js`。浏览器预览前可手动运行：

```powershell
.venv\Scripts\python.exe scripts\generate_feature_owners.py
```

生成文件已被 Git 忽略，只含页面名、显示工号和版本提交号，不包含邮箱或姓名。员工安装包会携带此文件，运行时无需 Git。源代码启动时生成失败会报告警告并保留已有标签；打包时失败会中止，防止发布未经核对的归属。新维护机需要完整历史和上述本地配置；不要从浅克隆或父仓库猜测作者。
