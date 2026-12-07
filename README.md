# AI Passport · Codex 同步脚本

用电脑通过蓝牙把 Codex 的剩余额度和 Token 用量同步到 AI Passport。设备须刷入支持电脑同步的固件，开机后会以 `Passport Codex` 广播。

## 快速开始

1. 下载并解压此仓库的 ZIP。电脑需要 Python 3.11 或更新版本、蓝牙，以及已登录自己账号的 Codex CLI。先在终端运行 `codex --version`，确认能找到 Codex。
2. 打开电脑蓝牙，启动 AI Passport。在解压后的目录执行以下命令。第一条只需安装一次。

   ```powershell
   python -m pip install -r requirements.txt
   python sync_quota.py --listen
   ```

3. 电脑出现 `Passport Codex connected` 后，短按设备中间的 **OK** 键。看到 `AI Passport confirmed the update` 即同步成功。之后保持脚本运行，按 OK 即可继续刷新。按 `Ctrl+C` 停止同步，设备可继续查看上次的数据。

如果 Codex 更新后出现找不到程序的错误，重新打开终端再运行同步命令。也可以用 `--codex` 指定当前 Codex 可执行文件的位置。

## 数据来源

脚本用电脑上已登录的 Codex CLI 查询额度和账号用量。如果账号的日统计还未更新，脚本会用本机 Codex 会话记录来估算当天和本周的 Token，设备会标注 `PC est.`。蓝牙同步发送统计数值和时间信息，不发送会话内容或登录凭据。

许可证见 [LICENSE](LICENSE)。
