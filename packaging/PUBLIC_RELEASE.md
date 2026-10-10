# 手动同步公开试用通道

私有源码仓库：`trhy123/annotation-reviewer`。公开下载与文档仓库：`trhy123/annotation-reviewer-release`。

工作流 `Sync public trial channel` 位于私有源码仓库，只能手动运行。现有构建工作流保持原用途：先生成私有 Release，再按需同步到公开仓库。

## 一次性配置

1. 在 GitHub 个人设置的 **Developer settings → Personal access tokens → Fine-grained tokens** 创建令牌，Resource owner 选择 `trhy123`，Repository access 仅选择 `annotation-reviewer-release`。
2. Repository permissions 设置 **Contents: Read and write**（文档提交、标签、Release 附件）、**Administration: Read and write**（更新仓库 About 描述）。Metadata 的只读权限会自动包含。无需授予私有源码仓库访问权限。
3. 在私有 `annotation-reviewer` 的 **Settings → Secrets and variables → Actions → New repository secret** 添加 `PUBLIC_RELEASE_TOKEN`，值为上面的令牌。不要将令牌写入代码、文档或聊天。

私有 Release 的读取使用工作流自带的 `GITHUB_TOKEN`，权限为 `contents: read`。公开仓库写入使用独立的 `PUBLIC_RELEASE_TOKEN`。

## 同步一个程序版本

1. 确认私有仓库中该版本的 Release 已发布并具有平台压缩包和 `SHA256SUMS.txt`。
2. 打开私有仓库 **Actions → Sync public trial channel → Run workflow**。`release_tag` 填版本标签，例如 `0.58`；`docs_ref` 此时忽略。
3. 工作流从该版本标签读取整个 `docs/` 和 `ARCHITECTURE.md`，生成公开下载入口 README 和版本来源清单。`docs/build_manual.py` 等文档脚本正常包含。
4. 平台 `.zip`、`.7z`、分卷附件及 `SHA256SUMS.txt` 会先下载、校验 SHA-256，再原样上传到公开仓库同名版本的 **Release 草稿**。分卷重组说明如存在也会同步。附件不进入 Git 文件历史。
5. 在公开仓库 **Releases** 打开草稿，手动补传合并 PDF 用户文档，检查后点 **Publish release**。需要的话在这里勾选最新版本；公开 Release 发布前普通用户不能下载草稿。

例如，维护者可以手动上传本地 `AnnotationReviewer用户文档_zh_202661010.pdf`。文件名和所在目录由维护者自己选择，工作流不会读取本地实验目录。

## 只更新公开文档

`release_tag` 留空，`docs_ref` 保持 `main`，即可同步当前主分支文档；也可以填写其他分支、标签或提交。不会创建 Release。

同步的 Git 文件严格限于 `docs/`（整个目录）、`ARCHITECTURE.md`、生成的 `README.md` 和 `release-manifest.json`。不会复制程序源码或私有 Git 历史。公开版本标签指向公开仓库自己的文档提交，因此 GitHub 自动生成的 Source code zip/tar.gz 也只包含文档。文档中的程序结构和代码片段按原内容公开。

公开仓库 About 描述为“Annotation Reviewer 在开放源代码之前的试用通道”加私有源码仓库当前描述；私有描述为空时只保留前面这句话。

## 多版本、重复同步与失败恢复

- 每个版本保留独立的公开标签和 Release，可在 Releases 中选择下载旧版；工作流不会删除私有 Release、旧的公开版本或手动上传的 PDF。
- 同一标签再次运行时，已有且校验一致的附件会跳过，只补齐草稿中缺少的附件。不会重新修改发布说明或已经保存的文档标签，也不会因重跑旧版而回退公开主分支文档。
- 同名附件内容不同、标签来源不同、公开仓库出现白名单以外的文件时会明确失败，不会覆盖。更新程序请使用新版本号。
- 已发布版本不会补传或替换附件；仅当已有附件完全一致时可以成功重复校验。额外的 PDF 附件保留。新同步的不同版本会更新公开主分支文档；补同步更旧的新标签后，可再运行一次“只更新文档”恢复主分支到 `main`。
- 中断后可重跑：已经推送的文档标签继续使用，未传完的草稿附件会补齐。校验失败发生在公开文档/Release 写入之前；上传失败可能留下草稿，不会自动发布不完整版本。
- 令牌过期或权限不足时按一次性配置更新 Secret。工作流不会从本机登录会话提取令牌。

GitHub Release 每个附件须小于 2 GiB；较大包继续使用现有构建流程的分卷方案。Git 文件不适合保存大型二进制包，GitHub 会拒绝超过 100 MiB 的常规 Git 文件；大 PDF 也应放入 Release 附件。

参考：[GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)、[GitHub 大文件限制](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github)、[仓库描述更新所需权限](https://docs.github.com/en/rest/repos/repos#update-a-repository)。
