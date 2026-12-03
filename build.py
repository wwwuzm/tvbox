#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
影视仓 / TVBox 订阅自动聚合
--------------------------------
1. 拉取 sources.json 里的上游配置（支持多仓，自动展开一层子仓）
2. 过滤掉会要求扫码/登录/验证码的站点：
     云盘网盘类(csp_Pan*)、官源类、ext 里带 token/cookie 的
3. 可选测活：对采集型站点真的发一次搜索请求，返回不了片名的判为死站
4. 输出：
     out/configs/*.json   每个上游过滤后的独立仓（最安全，不改原结构）
     out/config.json      合并后的单仓（站点逐个注入所属 jar 与绝对路径）
     out/index.json       多仓索引（影视仓只加这一个地址）
     out/report.txt       本次处理明细

用法：
    py -3.12 build.py --check --base https://raw.githubusercontent.com/用户名/仓库/main
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, urljoin
from urllib.request import Request, urlopen

UA = "okhttp/3.12.0"
MIRRORS = ["", "https://gh-proxy.org/", "https://hk.gh-proxy.com/", "https://gh-proxy.com/"]
TIMEOUT = 15

# 需要剔除的站点特征
DROP_API = re.compile(
    r"csp_Pan|PanAli|PanQuark|PanUC|PanBaidu|PanXunlei|PanTianyi|Pan123|PanGuangya|PanGuangYa",
    re.I,
)
DROP_NAME = re.compile(r"云盘|网盘|盘搜|官源|会员|VIP|付费|扫码|验证码|二维码", re.I)
DROP_EXT = re.compile(r"refresh_token|cookie|token=|access_token|扫码|验证码", re.I)


def fetch(url, timeout=TIMEOUT):
    """带镜像回退的下载。返回 (文本, 实际使用的地址)"""
    last = None
    for m in MIRRORS:
        u = m + url if m else url
        try:
            req = Request(u, headers={"User-Agent": UA})
            with urlopen(req, timeout=timeout) as r:
                raw = r.read()
            for enc in ("utf-8-sig", "utf-8", "gbk"):
                try:
                    return raw.decode(enc), u
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "ignore"), u
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"下载失败 {url}: {last}")


def loads_tolerant(text):
    """容忍 // 注释、块注释、结尾多余逗号、BOM"""
    s = text.lstrip("\ufeff")
    s = re.sub(r"(?m)^\s*//.*$", "", s)
    s = re.sub(r"/\*[\s\S]*?\*/", "", s)
    s = re.sub(r",\s*([}\]])", r"\1", s)
    return json.loads(s)


def classify(site, block=None):
    """返回剔除原因，None 表示保留"""
    api = str(site.get("api") or "")
    name = str(site.get("name") or "")
    ext = str(site.get("ext") or "")
    if block:
        for b in block.get("names", []):
            if b and b in name:
                return "黑名单(名称)"
        for b in block.get("apis", []):
            if b and b in api:
                return "黑名单(接口)"
    if DROP_API.search(api):
        return "云盘/网盘"
    if DROP_NAME.search(name):
        return "名称含云盘/官源/会员等"
    if ext and DROP_EXT.search(ext):
        return "需 token/cookie"
    return None


def absolutize(site, base_url):
    """把 ./xxx 这类相对路径改成绝对地址，避免合并后引用失效"""
    for k in ("api", "ext", "jar", "logo", "icon"):
        v = site.get(k)
        if isinstance(v, str) and v.startswith(("./", "../")):
            site[k] = urljoin(base_url, v)
    return site


def fix_spider(v, base_url):
    """spider/jar 可能是 ./jar/x.jar;md5;xxx 这种相对路径，转成绝对地址"""
    if not v:
        return v
    parts = str(v).split(";md5;")
    head = parts[0]
    if head.startswith(("./", "../")):
        head = urljoin(base_url, head)
    return ";md5;".join([head] + parts[1:])


def check_alive(site, keyword="庆余年"):
    """只对采集型站点测活：能返回片名就算活"""
    api = str(site.get("api") or "")
    if not api.startswith("http"):
        return None
    sep = "&" if "?" in api else "?"
    url = f"{api}{sep}ac=videolist&wd={quote(keyword)}"
    try:
        req = Request(url, headers={"User-Agent": UA})
        with urlopen(req, timeout=8) as r:
            body = r.read(200000).decode("utf-8", "ignore")
        return "vod_name" in body
    except Exception:  # noqa: BLE001
        return False


def load_source(entry, depth=0):
    """返回 [(显示名, 配置文件URL, 配置dict), ...]，多仓会展开一层"""
    name, url = entry["name"], entry["url"]
    text, used = fetch(url)
    data = loads_tolerant(text)
    if isinstance(data, dict) and data.get("urls"):
        out = []
        if depth >= 1:  # 只展开一层，避免无限递归
            return out
        for sub in data["urls"]:
            su = str(sub.get("url") or "").strip()
            if not su:
                continue
            try:
                out.extend(load_source({"name": sub.get("name") or su, "url": su}, depth + 1))
            except Exception as e:  # noqa: BLE001
                print(f"    ! 子仓失败 {sub.get('name')}: {e}")
        return out
    return [(name, used or url, data)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="对采集站测活，剔除死站")
    ap.add_argument("--base", default="", help="发布后的根地址，用于生成 index.json 的绝对链接")
    ap.add_argument("--base2", default="", help="备用通道根地址，生成 index-jsdelivr.json")
    ap.add_argument("--no-split", action="store_true", dest="no_split", help="只出合并仓，不生成各单仓")
    ap.add_argument("--sources", default="sources.json")
    ap.add_argument("--out", default="out")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    with open(args.sources, encoding="utf-8") as f:
        sources = json.load(f)

    block = {}
    if os.path.exists("blocklist.json"):
        try:
            with open("blocklist.json", encoding="utf-8") as f:
                block = json.load(f)
        except Exception:  # noqa: BLE001
            block = {}

    os.makedirs(os.path.join(args.out, "configs"), exist_ok=True)
    report, merged_sites, merged_spider, index_items = [], [], None, []
    grand_keep = grand_drop = 0

    for entry in sources:
        print(f"[拉取] {entry['name']}")
        try:
            subs = load_source(entry)
        except Exception as e:  # noqa: BLE001
            print(f"  x 失败: {e}")
            report.append(f"[失败] {entry['name']}  {e}")
            continue

        for sname, surl, data in subs:
            sites = data.get("sites") or []
            if not sites:
                report.append(f"[跳过] {sname}  无 sites 字段")
                continue

            kept, reasons, dead_n = [], {}, 0
            for s in sites:
                if not str(s.get("api") or "").strip():
                    reasons["无接口/说明条目"] = reasons.get("无接口/说明条目", 0) + 1
                    continue
                r = classify(s, block)
                if r:
                    reasons[r] = reasons.get(r, 0) + 1
                    continue
                kept.append(s)

            alive_note = ""
            if args.check:
                t1 = [s for s in kept if str(s.get("api") or "").startswith("http")]
                if t1:
                    alive = {}
                    with ThreadPoolExecutor(max_workers=args.workers) as ex:
                        futs = {ex.submit(check_alive, s): s for s in t1}
                        for fu in as_completed(futs):
                            alive[id(futs[fu])] = fu.result()
                    ok = sum(1 for v in alive.values() if v)
                    dead_n = len(t1) - ok
                    kept = [s for s in kept if alive.get(id(s), True) is not False]
                    alive_note = f"  采集站测活 {ok}/{len(t1)} 通"

            # 独立仓（--no-split 时不生成，只要合并仓）
            if not args.no_split:
                slug = re.sub(r"[^\w\u4e00-\u9fa5-]+", "_", sname)[:40]
                single = {k: v for k, v in data.items() if k not in ("sites",)}
                if single.get("spider"):
                    single["spider"] = fix_spider(single["spider"], surl)
                single["sites"] = [absolutize(dict(s), surl) for s in kept]
                with open(os.path.join(args.out, "configs", slug + ".json"), "w", encoding="utf-8") as f:
                    json.dump(single, f, ensure_ascii=False, indent=1)
                index_items.append({"name": sname, "file": f"configs/{slug}.json"})

            # 合并用：注入 jar、相对路径转绝对
            spider = fix_spider(data.get("spider"), surl)
            if spider and not merged_spider:
                merged_spider = spider
            for s in kept:
                s2 = dict(s)
                absolutize(s2, surl)
                if spider and not s2.get("jar"):
                    s2["jar"] = spider
                merged_sites.append(s2)

            grand_keep += len(kept)
            grand_drop += sum(reasons.values())
            detail = "、".join(f"{k}{v}" for k, v in reasons.items()) or "无"
            line = (f"{sname}：站点 {len(sites)} → 保留 {len(kept)}"
                    f"（规则剔除 {sum(reasons.values())}：{detail}；测活剔除 {dead_n}）{alive_note}")
            print("  " + line)
            report.append(line)

    # 合并前按接口地址去重（同一个采集站常被多个上游同时收录）
    seen, uniq = set(), []
    for s in merged_sites:
        api = str(s.get("api") or "")
        key = api if api.startswith("http") else f"{s.get('name')}|{api}|{s.get('ext')}"
        if key in seen:
            continue
        seen.add(key)
        uniq.append(s)
    dup_n = len(merged_sites) - len(uniq)
    merged_sites = uniq

    # 合并单仓
    # 影视仓首页左上角显示的是配置里的「第一个站点」的名字，所以把日期写进首站
    stamp = time.strftime("%Y%m%d")

    def make_head(kind):
        sites = [dict(s) for s in merged_sites]
        if sites:
            sites[0]["name"] = f"【更新日期:{stamp}】{kind}"
        cfg = {"name": f"【更新日期:{stamp}】{kind}"}
        if merged_spider:
            cfg["spider"] = merged_spider
        cfg["sites"] = sites
        return cfg

    for filename, kind in (("config.json", "主线路"), ("config-bak.json", "备用线路")):
        with open(os.path.join(args.out, filename), "w", encoding="utf-8") as f:
            json.dump(make_head(kind), f, ensure_ascii=False, indent=1)

    # 轻量版：只留不依赖 jar 的站点（type=1 采集站 + api 直接是 http 脚本）
    # 不带 spider 字段 → 客户端不会去下 1.9 MB 的 jar，加载只受配置体积影响
    def no_jar(s):
        return s.get("type") == 1 or str(s.get("api") or "").startswith("http")

    lean_sites = [dict(s) for s in merged_sites if no_jar(s)]
    if lean_sites:
        lean_sites[0]["name"] = f"【更新日期:{stamp}】主线路·轻量"
    with open(os.path.join(args.out, "config-lean.json"), "w", encoding="utf-8") as f:
        json.dump({"name": f"【更新日期:{stamp}】主线路·轻量", "sites": lean_sites},
                  f, ensure_ascii=False, indent=1)

    # 多仓索引：只放两条 —— 主线路 + 备用线路
    main_name = f"【{stamp}】主线路"
    bak_name = f"【{stamp}】备用线路"
    urls = []
    if args.base:
        urls.append({"name": main_name, "url": f"{args.base.rstrip('/')}/config.json"})
    else:
        urls.append({"name": main_name, "url": "./config.json"})
    if args.base2:
        urls.append({"name": bak_name, "url": f"{args.base2.rstrip('/')}/config-bak.json"})
    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"urls": urls}, f, ensure_ascii=False, indent=1)

    # 报告
    head = [
        "影视仓订阅构建报告",
        time.strftime("生成时间：%Y-%m-%d %H:%M:%S"),
        f"上游数量：{len(sources)}",
        f"合并仓站点：{len(merged_sites)}（跨源重复去掉 {dup_n}）    共剔除：{grand_drop}",
        f"测活：{'已开启' if args.check else '未开启'}",
        "",
        "明细：",
    ]
    with open(os.path.join(args.out, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(head + report + [""]))

    print()
    print(f"完成：合并仓 {len(merged_sites)} 个站点，剔除 {grand_drop} 个，输出目录 {args.out}")


if __name__ == "__main__":
    main()
