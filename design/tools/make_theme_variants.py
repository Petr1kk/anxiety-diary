"""Делает v2, v3, v7 из разметки v1: меняется только блок <style id="theme">."""
import re
from pathlib import Path
V = Path(__file__).resolve().parents[1] / "variants"
src = (V / "v1" / "index.html").read_text(encoding="utf-8")
THEMES = {
"v2": ("Рассвет (светлая тема)", """
/* v2 «Рассвет»: светлая тема — сейчас её фактически нет, приложение всегда тёмное */
:root{color-scheme:light;--bg:#FBF3EF;--card:#FFFFFF;--card-hi:#F7ECE8;--line:#EBD9D3;--ink:#2B1620;--mut:#765C66;
  --acc:#B03F6A;--acc-ink:#FFFFFF;--acc-soft:#F8E1EA;--lo:#A6DDBF;--mid:#F6D58A;--hi:#F5A9A9;
  --glass:rgba(255,250,247,.74);--glass-line:rgba(120,60,80,.14);--scrim:rgba(70,25,40,.22);
  --head:"Georgia","Times New Roman",serif;--hand:"Segoe Script","Snell Roundhand","Bradley Hand",cursive;
  --ui:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--sk:rgba(120,60,80,.08);--sk-hi:rgba(255,255,255,.7);--focus:#B03F6A}
body{background:radial-gradient(110% 50% at 90% -10%,#F7D9E3,transparent 60%),radial-gradient(80% 40% at -10% 40%,#FBE7D8,transparent 60%),var(--bg);color:var(--ink);font:15px/1.45 var(--ui)}
.card,.ent,.tile{box-shadow:0 1px 2px rgba(80,30,50,.05),0 8px 24px -16px rgba(80,30,50,.25)}
.acts .pri{background:var(--ink);color:#fff}
.deco{display:none}
"""),
"v3": ("Иней (зимняя тема)", """
/* v3 «Иней»: зимняя тема без телеграмной палитры — ночное небо, тёплые огни, гирлянда в своей полосе над шапкой */
:root{color-scheme:dark;--bg:#0D0B19;--card:rgba(214,220,255,.06);--card-hi:rgba(214,220,255,.1);--line:rgba(200,210,255,.14);
  --ink:#EEF0FF;--mut:#A8A9C9;--acc:#F2C879;--acc-ink:#24170A;--acc-soft:rgba(242,200,121,.14);--lo:#8FD9C0;--mid:#F2C879;--hi:#F29C8B;
  --glass:rgba(20,18,40,.66);--glass-line:rgba(200,210,255,.16);--scrim:rgba(5,4,14,.5);
  --head:"Georgia","Times New Roman",serif;--hand:"Segoe Script","Snell Roundhand","Bradley Hand",cursive;
  --ui:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--sk:rgba(214,220,255,.07);--sk-hi:rgba(214,220,255,.1);--focus:#F2C879}
body{background:radial-gradient(120% 50% at 80% -15%,rgba(70,60,140,.55),transparent 60%),radial-gradient(70% 40% at 0% 50%,rgba(40,70,120,.35),transparent 60%),var(--bg);color:var(--ink);font:15px/1.45 var(--ui)}
.deco{display:block;position:fixed;inset:0;pointer-events:none;z-index:0}.app{position:relative;z-index:1}
.app::before{content:"";position:fixed;left:0;right:0;top:0;height:24px;z-index:26;pointer-events:none;background:radial-gradient(120% 30px at 50% -14px,transparent 60%,rgba(200,210,255,.35) 62%,transparent 66%) 0 0/96px 24px}
.app::after{content:"";position:fixed;z-index:27;pointer-events:none;left:0;right:0;top:0;height:22px;
  background:radial-gradient(circle at 12px 14px,#F2C879 3.2px,transparent 4px) 0 0/48px 22px,radial-gradient(circle at 36px 10px,#F29C8B 3.2px,transparent 4px) 0 0/48px 22px,
  radial-gradient(circle at 24px 16px,#8FD9C0 3.2px,transparent 4px) 24px 0/96px 22px;filter:drop-shadow(0 0 4px rgba(242,200,121,.7));animation:glow 3.2s ease-in-out infinite alternate}
.deco::after{content:"";position:absolute;left:0;right:0;top:-100%;height:200%;opacity:.5;
  background:radial-gradient(circle,#fff 1.2px,transparent 1.8px) 13px 7px/97px 131px,radial-gradient(circle,#fff .8px,transparent 1.3px) 51px 77px/173px 211px,radial-gradient(circle,rgba(255,255,255,.7) .7px,transparent 1.2px) 29px 41px/59px 83px;
  animation:snow 22s linear infinite;will-change:transform}
@keyframes glow{to{opacity:.55}}@keyframes snow{to{transform:translate3d(0,50%,0)}}
.app .top{padding-top:max(34px,calc(env(safe-area-inset-top) + 26px))}
.hello b{color:#CFE3FF}
.ent.open{background:linear-gradient(160deg,rgba(242,200,121,.12),var(--card) 60%)}
"""),
"v7": ("Ясный (крупно и контрастно)", """
/* v7 «Ясный»: доступность прежде всего — системный шрифт, крупнее, контраст AA+, без размытия и градиентов */
:root{color-scheme:dark;--bg:#121014;--card:#1D1A21;--card-hi:#2A2630;--line:#3A3540;--ink:#FFFFFF;--mut:#D2CBD6;
  --acc:#FFB0CD;--acc-ink:#2A0E1A;--acc-soft:#3A2230;--lo:#8EE0B4;--mid:#FFD27A;--hi:#FF9E9E;
  --glass:#1D1A21;--glass-line:#3A3540;--scrim:rgba(0,0,0,.6);
  --head:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--hand:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --ui:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--sk:#24212A;--sk-hi:#2E2A35;--focus:#FFFFFF}
body{background:var(--bg);color:var(--ink);font:17px/1.5 var(--ui)}
.drawer .scrim,.drawer .panel,nav.bar{-webkit-backdrop-filter:none!important;backdrop-filter:none!important}
.hello b{font-weight:800;font-size:22px}.ttl h1{font-size:22px}.card h2,.sec h2{font-size:19px}
.moods button{font-size:12.5px;min-height:64px}.tag{font-size:13px}.ent h3{font-size:18px}
nav.bar button{font-size:12.5px;min-height:56px}.cta{min-height:60px;font-size:18px}
.deco{display:none}
"""),
}
for v, (name, css) in THEMES.items():
    out = re.sub(r'<style id="theme">.*?</style>', '<style id="theme">' + css + '</style>', src, flags=re.S)
    out = out.replace("<title>v1 · Свеча — макет</title>", f"<title>{v} · {name} — макет</title>")
    (V / v).mkdir(exist_ok=True)
    (V / v / "index.html").write_text(out, encoding="utf-8")
print("ok")
