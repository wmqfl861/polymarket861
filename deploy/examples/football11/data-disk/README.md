# 数据盘部署

在已审核提交的仓库根运行以下命令。主机使用 Python 3.12、systemd，数据盘挂载于 `/mnt/d`。本例的 Linux 账号 `ubuntu` 通过同名组读取研究汇总，独立服务账号保管原始数据。共享目录的父目录只需允许该组遍历。

```bash
set -eu
base=/mnt/d/polymarket861-football11
commit=$(git rev-parse HEAD)
release="$base/releases/$commit"
example=deploy/examples/football11

getent passwd pm861-football11 >/dev/null || sudo useradd --system --user-group \
    --no-create-home --home-dir "$base/state" --shell /usr/sbin/nologin pm861-football11
sudo install -d -m 0755 "$base/releases"
sudo install -d -m 0700 -o pm861-football11 -g pm861-football11 "$base/state"
sudo install -d -m 0755 /var/lib/polymarket861-research
sudo install -d -m 2750 -o pm861-football11 -g ubuntu /var/lib/polymarket861-research/football11
sudo install -d -m 0755 /etc/polymarket861 /usr/local/libexec
if ! sudo test -e /etc/polymarket861/football11.env; then
    sudo install -m 0600 /dev/null /etc/polymarket861/football11.env
fi

# 在本地空构建目录中使用已提交的原件，避免安装未提交的改动。
build=$(mktemp -d)
git archive "$commit" | tar -x -C "$build"
python3.12 -m venv "$build/tooling"
"$build/tooling/bin/python" -m pip wheel -c "$build/constraints/research.txt" \
    --wheel-dir "$build/wheels" "$build"
sudo python3.12 -m venv "$release"
sudo "$release/bin/python" -m pip install --no-index --find-links "$build/wheels" \
    -c "$build/constraints/research.txt" "$build"/wheels/polymarket861-*.whl
sudo "$release/bin/python" -m pip check
sudo -u pm861-football11 "$release/bin/pm861" --version
sudo ln -s "$release" "$base/.next-$commit"
sudo mv -Tf "$base/.next-$commit" "$base/current"

sudo install -m 0644 "$example"/pm861-football11* /etc/systemd/system/
sudo install -d -m 0755 /etc/systemd/system/pm861-football11@.service.d
sudo install -m 0644 "$example/data-disk/service.conf" \
    /etc/systemd/system/pm861-football11@.service.d/50-data-disk.conf
sudo install -m 0755 "$example/data-disk/run-and-publish.py" /usr/local/libexec/pm861-football11-run-and-publish
sudo systemctl daemon-reload
sudo systemctl start pm861-football11@collect.service
sudo systemctl start pm861-football11@lineups.service pm861-football11@scan.service
sudo systemctl enable --now pm861-football11-collect.timer pm861-football11-lineups.timer pm861-football11-scan.timer pm861-football11-pilot-markets.timer
sudo systemctl start pm861-football11@pilot-markets.service
```

用 `sudoedit /etc/polymarket861/football11.env` 在主机填写 `BZZOIRO_API_TOKEN`。该文件归 `root:root`，权限为 `0600`，由 systemd 在启动实例时读取。保存后可以直接运行 `sudo systemctl start pm861-football11@collect.service` 立即获取已授权的赛程。报价扫描独立运行。

```bash
systemctl list-timers --all 'pm861-football11-*'
sudo journalctl -u 'pm861-football11@*.service' -n 80
sudo -u pm861-football11 /mnt/d/polymarket861-football11/current/bin/pm861 \
    --data-dir /mnt/d/polymarket861-football11/state football11 status
systemctl show pm861-football11@pilot-markets.service -p Result -p ExecMainStatus
stat -c '%U:%G %a %n' /var/lib/polymarket861-research/football11/observations.json
```

每个实例在专用 Python 进程中使用原生 `football11` 参数注册、数据域检查和采集函数。采集完成后，同一进程在独占锁内调用项目的 `football11.status`，校验 11 个研究条目，在同目录原子替换 `observations.json`。原始收据数据库归服务账号，权限为 `0600`。每项定时器都指定固定的 oneshot 实例，systemd 会合并同一实例重复的启动请求。

逐场盘口实例每分钟的 05 和 35 秒核对到期窗口。空窗口返回空的 `attempts`，下次继续检查。用 `football11 status --detail` 查实际六个方向的回执，以及正式赛程、BSD 和交易场所各自的分母。[逐场盘口与首发回执](../../../../docs/football-11-plan/PILOT-MARKETS.md)

如果本机赔率采集已使用项目登记的只读解析目录，且该目录通过同一 Gamma 域名的 TLS 主机名验证，可以为公开盘口目录扫描复用现有配置。从检出根目录执行下列命令，下一次原定时任务会应用该挂载。按 11 个联赛的 HTTP 状态、完整正文摘要和收件时钟验收。[实际诊断](../../../../docs/football-11-plan/TRANSPORT-DIAGNOSTICS.md)

```bash
test -d /etc/polymarket861/epl-resolver
sudo install -D -m 0644 deploy/examples/epl-resolver/60-wikimedia-resolution.conf \
  /etc/systemd/system/pm861-football11@scan.service.d/60-public-catalog-resolver.conf
sudo systemctl daemon-reload
systemctl show pm861-football11@scan.service -p BindReadOnlyPaths
systemctl status pm861-football11-scan.timer
```
