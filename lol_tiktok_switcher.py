#!/usr/bin/env python3
"""
==========================================================
  英雄联盟 死亡自动切换抖音 脚本
  LOL Death → TikTok Auto Switcher
==========================================================

功能：
  💀 你在LOL中阵亡 → 自动切换到抖音窗口，按空格播放视频
  ✨ 你复活 → 自动按空格暂停抖音，切回英雄联盟

原理：
  通过 LOL Live Client Data API (端口 2999) 实时监听游戏事件，
  检测 ChampionKill（死亡）和 ChampionRespawn（复活）事件，
  然后通过 Windows API 控制窗口切换和按键。

使用方法：
  1. 先在浏览器或抖音客户端中打开抖音
  2. 运行此脚本: python lol_tiktok_switcher.py
  3. 正常进入LOL对局即可，脚本会自动生效
  4. 按 Ctrl+C 退出脚本

依赖（脚本首次运行时会自动安装）：
  pip install psutil pywin32 requests
"""

import json
import time
import ssl
import sys
import os
import urllib.request
import urllib.error

# ============================================================
#                        配  置  区
# ============================================================

# 抖音窗口标题关键词（不区分大小写，匹配任一即可）
#  浏览器标签页标题通常包含 "抖音" 或 "Douyin"
#  抖音PC客户端窗口标题通常包含 "抖音"
TIKTOK_WINDOW_KEYWORDS = ["抖音", "douyin", "tiktok"]

# 排除关键词：窗口标题包含这些关键词的，不会被识别为抖音窗口
# 防止 IDE/编辑器/终端窗口被误识别（如 VS Code 打开 lol_tiktok_switcher.py）
TIKTOK_EXCLUDE_KEYWORDS = [
    "visual studio code", "visual studio", "vscode",
    "sublime", "notepad", "pycharm", "intellij",
    "terminal", "powershell", "cmd.exe", "命令提示符",
    "windows powershell", "console",
]

# LOL 窗口标题关键词
LOL_WINDOW_KEYWORDS = ["League of Legends", "英雄联盟"]

# 游戏数据轮询间隔（秒）
POLL_INTERVAL = 1.0

# 死亡后延迟多久再切换（秒）— 等死亡动画
DEATH_SWITCH_DELAY = 2.5

# 复活后提前多久切回（秒）— 提前切回，不耽误操作
RESPAWN_EARLY = 0.5

# 备用血量检测的最小死亡时长（秒）— 防止刚死亡时 API 数据未更新导致误判复活
MIN_DEATH_DURATION_FOR_HP_CHECK = 3.0

# 切换窗口后的稳定等待时间（秒）
SWITCH_WAIT = 0.4

# ============================================================
#                        脚  本  本  体
# ============================================================


def check_and_install_deps():
    """检查并自动安装依赖"""
    deps = {"psutil": "psutil", "pywin32": "win32gui", "requests": "requests"}
    missing = []
    for pip_name, import_name in deps.items():
        try:
            __import__(import_name)
        except ImportError:
            missing.append(pip_name)

    if missing:
        print(f"📦 正在安装依赖: {', '.join(missing)}...")
        import subprocess
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--quiet"] + missing
        )
        print("✅ 依赖安装完成\n")
        # 重新导入 win32 模块（pywin32 安装后需要重启解释器）
        print("🔄 pywin32 安装后需要重启，正在重新启动脚本...\n")
        os.execv(sys.executable, [sys.executable] + sys.argv)


# 在模块级别检查依赖
check_and_install_deps()

import win32gui
import win32con
import win32api
import win32process
import psutil


# ─── 窗口管理 ────────────────────────────────────────────────


def find_window_by_keywords(keywords: list, exclude_keywords: list = None) -> list:
    """根据标题关键词查找可见窗口，返回 [(hwnd, title), ...]"""
    results = []
    exclude_keywords = exclude_keywords or []

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if title:
            title_lower = title.lower()
            # 先检查排除关键词
            for ex_kw in exclude_keywords:
                if ex_kw in title_lower:
                    return True  # 跳过此窗口
            # 再检查匹配关键词
            for kw in keywords:
                if kw.lower() in title_lower:
                    results.append((hwnd, title))
                    break
        return True

    win32gui.EnumWindows(callback, None)
    return results


def focus_window(hwnd: int) -> bool:
    """将指定窗口带到前台，支持从最小化恢复"""
    try:
        if not win32gui.IsWindow(hwnd):
            return False
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        # 模拟 Alt 键防止 SetForegroundWindow 被系统拦截
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        win32gui.SetForegroundWindow(hwnd)
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(SWITCH_WAIT)
        return True
    except Exception:
        return False


def send_space_key():
    """发送空格键（抖音/YouTube 等视频网站的播放/暂停快捷键）"""
    try:
        win32api.keybd_event(win32con.VK_SPACE, 0, 0, 0)
        time.sleep(0.05)
        win32api.keybd_event(win32con.VK_SPACE, 0, win32con.KEYEVENTF_KEYUP, 0)
    except Exception:
        pass


# ─── LOL API 通信 ────────────────────────────────────────────


def create_ssl_context():
    """创建忽略证书验证的 SSL 上下文（LOL API 使用自签名证书）"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


SSL_CTX = create_ssl_context()
API_BASE = "https://127.0.0.1:2999/liveclientdata"


def api_get(endpoint: str, timeout: float = 2.0):
    """调用 LOL Live Client Data API，失败返回 None"""
    try:
        url = f"{API_BASE}/{endpoint}"
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        with urllib.request.urlopen(req, context=SSL_CTX, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, Exception):
        return None


def get_events() -> list:
    """获取游戏事件列表（增量，从游戏开始累积）"""
    data = api_get("eventdata")
    if data is None:
        return []
    return data.get("Events", [])


def get_active_player() -> dict:
    """获取本地玩家信息"""
    data = api_get("activeplayer")
    return data or {}


def get_all_game_data() -> dict:
    """获取完整游戏数据"""
    data = api_get("allgamedata")
    return data or {}


# ─── 主逻辑 ──────────────────────────────────────────────────


class LolTikTokSwitcher:
    """英雄联盟死亡自动切换抖音"""

    def __init__(self):
        self.running = True
        self.in_game = False
        self.is_dead = False
        self.death_time = 0.0
        self.last_event_idx = 0
        self.local_player_name = ""
        self.champion_name = ""
        self.tiktok_hwnd = None
        self.lol_hwnd = None
        # 非阻塞死亡切换：记录需要延迟执行切换的状态
        self._pending_death_switch = False
        self._death_killer = ""
        self._death_assisters = []

    def print_banner(self):
        """打印启动横幅"""
        print()
        print("=" * 55)
        print("  🎮  英雄联盟 死亡自动切换抖音  v1.0")
        print("=" * 55)
        print()
        print("  💀 阵亡  →  切换抖音，自动播放")
        print("  ✨ 复活  →  暂停抖音，切回LOL")
        print()
        print("  按 Ctrl+C 退出脚本")
        print()

    def scan_windows(self):
        """扫描并报告当前窗口状态"""
        print("🔍 扫描窗口...")
        print("-" * 40)

        tiktok_wins = find_window_by_keywords(TIKTOK_WINDOW_KEYWORDS, TIKTOK_EXCLUDE_KEYWORDS)
        if tiktok_wins:
            self.tiktok_hwnd = tiktok_wins[0][0]
            print(f"  ✅ 抖音窗口: {tiktok_wins[0][1]}")
        else:
            print(f"  ⚠️  未找到抖音窗口！")
            print(f"     请先在浏览器中打开抖音网页版 (douyin.com)")
            print(f"     或打开抖音PC客户端")
            # 调试：列出所有包含 tiktok 关键词的窗口（含被排除的）
            all_tiktok = find_window_by_keywords(TIKTOK_WINDOW_KEYWORDS)
            if all_tiktok:
                print(f"  [DEBUG] 包含tiktok关键词但被排除的窗口:")
                for hwnd, title in all_tiktok:
                    print(f"    → {title}")

        lol_wins = find_window_by_keywords(LOL_WINDOW_KEYWORDS)
        if lol_wins:
            self.lol_hwnd = lol_wins[0][0]
            print(f"  ✅ LOL 窗口: {lol_wins[0][1]}")
        else:
            print(f"  ℹ️  未找到LOL窗口（进入游戏后会自动检测）")

        print("-" * 40)
        print()
        print("⏳ 等待进入游戏...")
        print("   (进入召唤师峡谷/大乱斗后脚本自动生效)")
        print()

    def refresh_lol_hwnd(self):
        """刷新LOL窗口句柄（游戏窗口可能不同于客户端窗口）"""
        lol_wins = find_window_by_keywords(LOL_WINDOW_KEYWORDS)
        if lol_wins:
            self.lol_hwnd = lol_wins[0][0]

    def on_game_start(self, game_data: dict):
        """游戏开始时初始化"""
        player = get_active_player()
        self.local_player_name = player.get("summonerName", "")
        self.champion_name = player.get("championName", "未知英雄")
        # callee 也可能有玩家名
        if not self.local_player_name:
            all_data = game_data or {}
            ap = all_data.get("activePlayer", {})
            self.local_player_name = ap.get("summonerName", "")
            self.champion_name = ap.get("championName", self.champion_name)

        print(f"\n{'='*55}")
        print(f"  🎮 游戏开始！")
        print(f"  👤 召唤师: {self.local_player_name}")
        print(f"  🏆 英雄:   {self.champion_name}")
        print(f"{'='*55}")
        print(f"  💀 等待阵亡中... 好好打别送！\n")

    def on_death(self, killer: str = "", assisters: list = None):
        """阵亡时的处理（非阻塞：只记录状态，实际切换由主循环延迟执行）"""
        if self.is_dead:
            return

        self.is_dead = True
        self.death_time = time.time()
        self._pending_death_switch = True
        self._death_killer = killer or ""
        self._death_assisters = assisters or []

        assist_str = ""
        if assisters:
            assist_str = f" + {'、'.join(assisters)}" if assisters else ""

        print(f"\n💀 {'='*45}")
        print(f"  你已经死亡！")
        if killer:
            print(f"  击杀者: {killer}{assist_str}")
        print(f"  等待死亡动画后切换至抖音...")
        print(f"{'='*45}")

    def _do_death_switch(self):
        """实际执行死亡后切换到抖音的操作（由主循环在延迟后调用）"""
        # 刷新抖音窗口句柄
        tiktok_wins = find_window_by_keywords(TIKTOK_WINDOW_KEYWORDS, TIKTOK_EXCLUDE_KEYWORDS)
        if not tiktok_wins:
            print("  ⚠️  未找到抖音窗口！请打开抖音网页版或客户端")
            # 调试：列出所有包含 tiktok 关键词的窗口（含被排除的）
            all_tiktok = find_window_by_keywords(TIKTOK_WINDOW_KEYWORDS)
            if all_tiktok:
                print(f"  [DEBUG] 包含tiktok关键词但被排除的窗口:")
                for hwnd, title in all_tiktok:
                    print(f"    → {title}")
            return

        self.tiktok_hwnd = tiktok_wins[0][0]
        title = tiktok_wins[0][1]
        print(f"  📱 切换至: {title}")

        if focus_window(self.tiktok_hwnd):
            time.sleep(0.3)
            send_space_key()
            print(f"  ▶️  空格已发送（播放视频）")
        else:
            print(f"  ⚠️  无法切换到抖音窗口")

    def on_respawn(self):
        """复活时的处理"""
        if not self.is_dead:
            return

        # 取消待执行的死亡切换（极少数情况：复活很快，切换还没来得及执行）
        self._pending_death_switch = False

        dead_duration = time.time() - self.death_time
        self.is_dead = False

        print(f"\n✨ {'='*45}")
        print(f"  你已复活！")
        print(f"  阵亡时长: {dead_duration:.1f} 秒")
        print(f"{'='*45}")

        # 暂停抖音
        if self.tiktok_hwnd and win32gui.IsWindow(self.tiktok_hwnd):
            print(f"  ⏸️  暂停抖音...")
            focus_window(self.tiktok_hwnd)
            time.sleep(0.2)
            send_space_key()

        # 切回LOL
        self.refresh_lol_hwnd()
        if self.lol_hwnd and win32gui.IsWindow(self.lol_hwnd):
            title = win32gui.GetWindowText(self.lol_hwnd)
            print(f"  🎮 切回游戏: {title}")
            # 稍微提前一点切回，让你能准备
            if RESPAWN_EARLY > 0:
                time.sleep(RESPAWN_EARLY)
            focus_window(self.lol_hwnd)
        else:
            print(f"  ⚠️  未找到LOL窗口")

    def process_events(self, events: list):
        """处理游戏事件"""
        new_events = events[self.last_event_idx :]

        for event in new_events:
            event_name = event.get("EventName", "")

            # 调试：打印所有非 GameStart 事件，方便排查匹配问题
            if event_name not in ("GameStart",):
                print(f"  [DEBUG] 事件: {event_name} | 数据: {json.dumps(event, ensure_ascii=False)}")

            if event_name == "ChampionKill":
                victim = event.get("VictimName", "")
                # 同时用召唤师名和英雄名匹配（不同版本 API 返回不同格式）
                if victim and (victim == self.local_player_name
                               or victim == self.champion_name
                               or self.local_player_name.lower() in victim.lower()
                               or victim.lower() in self.local_player_name.lower()):
                    print(f"  [DEBUG] 死亡匹配成功! victim={victim}, local={self.local_player_name}, champ={self.champion_name}")
                    killer = event.get("KillerName", "")
                    assisters = event.get("Assisters", [])
                    self.on_death(killer, assisters)

            elif event_name == "ChampionRespawn":
                # 复活事件：优先用 RespawnerName 匹配，兜底用死亡状态
                respawner = event.get("RespawnerName", "")
                if respawner and (respawner == self.local_player_name
                                  or respawner == self.champion_name
                                  or self.local_player_name.lower() in respawner.lower()
                                  or respawner.lower() in self.local_player_name.lower()):
                    self.on_respawn()
                elif not respawner and self.is_dead:
                    # 有些版本的 API 不返回 RespawnerName
                    self.on_respawn()

        self.last_event_idx = len(events)

    def check_player_alive(self, game_data: dict) -> bool:
        """
        通过检查活跃玩家的血量来双重确认生死状态。
        屏幕显示灰色（死亡）时，API 返回的 currentHealth 通常 ≤ 0。
        返回 True 表示存活，False 表示已阵亡。
        """
        try:
            player = game_data.get("activePlayer", {})
            champ_stats = player.get("championStats", {})
            hp = champ_stats.get("currentHealth", 9999)
            return hp > 0
        except Exception:
            return True  # 不确定时假设存活

    def run(self):
        """主循环"""
        self.print_banner()
        self.scan_windows()

        connection_lost_count = 0
        last_heartbeat = 0
        tick = 0

        while self.running:
            try:
                tick += 1
                events = get_events()
                game_data = get_all_game_data()

                if game_data is None:
                    # 游戏 API 不可用
                    connection_lost_count += 1

                    if self.in_game and connection_lost_count > 3:
                        # 游戏可能已结束
                        print("🚪 游戏已结束")
                        self.in_game = False
                        self.is_dead = False
                        self._pending_death_switch = False
                        self.last_event_idx = 0
                        self.local_player_name = ""
                        print("⏳ 等待下一局游戏...\n")
                        connection_lost_count = 0

                    # 非游戏中，每 10 秒打印一个心跳点
                    if not self.in_game and tick % 10 == 0:
                        print(".", end="", flush=True)

                else:
                    connection_lost_count = 0

                    if not self.in_game:
                        self.in_game = True
                        self.last_event_idx = 0
                        self.is_dead = False
                        self._pending_death_switch = False
                        self.on_game_start(game_data)

                    # 事件驱动的死亡/复活检测
                    if events:
                        self.process_events(events)

                    # 非阻塞死亡切换：等待死亡动画结束后再切到抖音
                    if self._pending_death_switch:
                        if time.time() - self.death_time >= DEATH_SWITCH_DELAY:
                            self._do_death_switch()
                            self._pending_death_switch = False

                    # 备用检测：通过血量二次确认复活（兜底事件丢失的情况）
                    # 注意：必须重新获取最新数据，不能用函数开头那个旧 game_data，
                    # 否则 on_death 刚设置 is_dead=True，旧数据可能还显示 HP>0，
                    # 导致立即错误触发 on_respawn，把刚切的抖音又切回来
                    # 增加最小死亡时长限制，确保死亡后 API 有足够时间更新血量数据
                    if self.is_dead:
                        dead_duration = time.time() - self.death_time
                        if dead_duration >= MIN_DEATH_DURATION_FOR_HP_CHECK:
                            fresh_data = get_all_game_data()
                            if fresh_data and self.check_player_alive(fresh_data):
                                self.on_respawn()

                    # 备用检测：通过血量检测死亡（兜底事件丢失/匹配失败的情况）
                    # 当脚本认为你还活着，但血量已经归零，说明事件漏了，手动触发死亡
                    if not self.is_dead and not self._pending_death_switch:
                        fresh_data = get_all_game_data()
                        if fresh_data and not self.check_player_alive(fresh_data):
                            print(f"  [DEBUG] HP兜底检测到死亡（血量≤0），触发 on_death")
                            self.on_death(killer="", assisters=[])

                    # 游戏中每 30 秒打印状态
                    now = time.time()
                    if now - last_heartbeat >= 30:
                        last_heartbeat = now
                        if self.is_dead:
                            dead_for = now - self.death_time
                            print(f"  💀 仍在阵亡中... (已躺 {dead_for:.0f} 秒)")
                        else:
                            print(f"  ❤️  存活中，等待阵亡...")

                time.sleep(POLL_INTERVAL)

            except KeyboardInterrupt:
                self.running = False
                break
            except Exception as e:
                print(f"  ⚠️ 运行错误: {e}")
                time.sleep(POLL_INTERVAL)

        print("\n👋 脚本已安全退出，下把继续加油！\n")


# ─── 入口 ─────────────────────────────────────────────────────

if __name__ == "__main__":
    # Windows 下处理 Ctrl+C 更优雅
    if os.name == "nt":
        import signal

        def _sigint_handler(sig, frame):
            print("\n\n🛑 收到退出信号...")
            sys.exit(0)

        signal.signal(signal.SIGINT, _sigint_handler)

    switcher = LolTikTokSwitcher()
    switcher.run()
