# 足球与 NBA 赛前盘口采集

本机每五分钟在第 30 秒运行一次 `pm861-sports-odds.service`，查询未来 24 小时内 16 个足球联赛和 NBA 的公开盘口。systemd 将同一服务的并发启动合并。行情的实际有效期见每个方向的 `valid_until`。定时器间隔期间，查询会按读取时间标记过期。

运行账号为 `pm861-sports-odds`。服务借用本机已有的 `/etc/polymarket861/epl-resolver`，只在自己的挂载命名空间覆盖 systemd 的解析器配置。私有数据库位于数据盘的 `/mnt/d/polymarket861-sports-odds/state/sports-odds/odds.sqlite3`。研究账号通过 `ubuntu` 组读取原子发布的 `/var/lib/polymarket861-research/sports-odds/latest.json`。

## 安装与更新

在数据盘上正式检出的仓库根目录运行。以下示例使用 Debian/Ubuntu 的 Python 3.12、venv、systemd 和本机现役解析器。发布版本以 Git 提交号命名。可复用该主机已经过核验的依赖 wheel 目录，例如在下面脚本运行前设置 `PIP_NO_INDEX=1` 和 `PIP_FIND_LINKS=/absolute/path/to/wheelhouse`。wheel 目录需包含 setuptools 及与 constraints 相符的运行依赖。

```bash
set -eu
base=/mnt/d/polymarket861-sports-odds
revision=$(git rev-parse HEAD)
release="$base/releases/$revision"
example=deploy/examples/sports-odds
test -r /etc/polymarket861/epl-resolver/stub-resolv.conf

getent passwd pm861-sports-odds >/dev/null || sudo useradd --system --user-group \
  --no-create-home --home-dir "$base/state" --shell /usr/sbin/nologin pm861-sports-odds
sudo install -d -m 0755 "$base" "$base/releases" /var/lib/polymarket861-research
sudo install -d -m 0700 -o pm861-sports-odds -g pm861-sports-odds "$base/state"
sudo install -d -m 2750 -o pm861-sports-odds -g ubuntu /var/lib/polymarket861-research/sports-odds

build=$(mktemp -d)
mkdir "$build/src" "$build/wheels"
git archive "$revision" | tar -x -C "$build/src"
if ! sudo test -f "$release/.installed"; then
  python3.12 -m venv "$build/tools"
  "$build/tools/bin/python" -m pip wheel -c "$build/src/constraints/research.txt" \
    --wheel-dir "$build/wheels" "$build/src"
  sudo python3.12 -m venv "$release"
  sudo "$release/bin/python" -m pip install --no-index --find-links "$build/wheels" \
    -c "$build/src/constraints/research.txt" "$build"/wheels/polymarket861-*.whl
  sudo "$release/bin/python" -m pip check
  sudo -u pm861-sports-odds "$release/bin/python" -I -B -m polymarket861 sports-odds scan --help
  sudo -u pm861-sports-odds "$release/bin/python" -I -B -m polymarket861 sports-odds status --help
  sudo install -D -m 0755 "$build/src/$example/pm861-sports-odds" "$release/$example/pm861-sports-odds"
  sudo touch "$release/.installed"
fi

sudo install -m 0644 "$build/src/$example"/pm861-sports-odds.{service,timer} /etc/systemd/system/
sudo ln -s "$release" "$base/.next-$$"
sudo mv -Tf "$base/.next-$$" "$base/current"
sudo systemctl daemon-reload
sudo systemd-analyze verify pm861-sports-odds.service pm861-sports-odds.timer
sudo systemctl enable --now pm861-sports-odds.timer
sudo systemctl start pm861-sports-odds.service
install -d -m 0755 ~/.local/bin
ln -sfn "$base/current/$example/pm861-sports-odds" ~/.local/bin/pm861-sports-odds
rm -r -- "$build"
```

系统服务拥有原始回执与所有写入权限。切换 `current` 即可更新解释器和项目版本，并保留数据库。若需回退，把 `current` 原子切回上一个已验证的 release，重跑服务即可。

## 日常检查

```bash
pm861-sports-odds
pm861-sports-odds status --league epl nba --family spread --detail
pm861-sports-odds status --league epl --family btts --detail
pm861-sports-odds scan
systemctl list-timers --all pm861-sports-odds.timer
sudo journalctl -u pm861-sports-odds.service -n 40
```

用户命令默认读取已发布快照，也支持 `home_total` 和 `away_total`。主动刷新使用同一个 systemd 实例，沿用生产网络配置。联赛目录状态、已挂牌数量及各方向报价在快照中分别提供。初次安装或修复后，检查快照的 `checked_at`、`state`、`leagues` 与 `quotes`，可区分没有赛程、没有挂牌、盘口价差较宽及网络失败。[赔率字段与策略范围](../../../docs/SPORTS-MARKET-ODDS.md)

## 候选容量告警

`pm861-sports-odds-watchdog.service` 和同名 `.timer` 随仓供审核，独立于采集器。目标部署为每小时 UTC 第 2、17、32、47 分按 `pm861-sports-odds` 账号执行。它关闭网络，以只读方式查看数据盘、赔率归档和公开快照，只在现有 `pm861-sports-odds:ubuntu`、2750 的发布目录内写入运维收件箱。普通安装步骤仅安装采集服务。部署该候选需要发布已过检查、包含 `polymarket861.sports_odds_watchdog` 的版本并单独安装及启用这对单元。

部署后本机运维账号 `ubuntu` 可通过以下命令查看收件箱、最近的退出状态与执行日志。

```bash
pm861-sports-odds alerts
systemctl status pm861-sports-odds-watchdog.service
journalctl -u pm861-sports-odds-watchdog.service -n 20
```

`/var/lib/polymarket861-research/sports-odds/operations-alert.json` 权限 0640，记录最新状态、最近 32 次告警原因变化和恢复，以及最近 9 个 UTC 日的首个物理测量。`daily_changes` 同时报经过小时数和增长字节，便于发现缺日或不足一天的间隔。触及容量阈值、90 天全量预计超出余量、采集报告陈旧或不可读时，退出码为 1，systemd 将该次执行记为失败。收到正常的最新报告并具备所需空间后恢复为 `ok`。2026 年 11 月 30 日的告警演练和生产容量测算见[归档交接](../../../docs/SPORTS-MARKET-ODDS.md)。
