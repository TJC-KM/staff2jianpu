/* 右上角「複製連結」按鈕。獨立一個檔案，可以直接複製到別的專案用。
 *
 * 用法：把這個檔案放進專案，在 </body> 前面加一行
 *   <script src="share-link.js" data-title="五線譜加簡譜" data-emoji="🎵"></script>
 *
 *   data-title  複製出去的名稱。沒寫就用 og:title，再沒有就用網頁標題
 *   data-emoji  名稱前面的小圖示。沒寫就用 🔗
 *   data-url    要分享的網址。沒寫就用目前的網址（不含 ? 和 # 後面的部分）
 *
 * 不想浮在右上角（例如版面上已經有標題列）：在想放的位置加 <span id="share-link"></span>，按鈕會放進去。
 *
 * 按下去複製「🎵 五線譜加簡譜」＋換行＋網址，畫面下方出現「已複製」。
 * 剪貼簿被擋的時候（LINE 內建瀏覽器常見），跳出對話框讓人自己長按複製網址。
 *
 * 網頁本身要有 og:title、og:description、og:image，貼到 LINE 才會有預覽卡片。
 * 舊的瀏覽器也要能跑，所以不用 =>、const 這些新語法。
 */
(function () {
  var me = document.currentScript;
  var cfg = (me && me.dataset) || {};

  function meta(property) {
    var m = document.querySelector('meta[property="' + property + '"]');
    return m && m.content;
  }

  function copyOld(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-1000px";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(
        function () { return true; },
        function () { return copyOld(text); });
    }
    return Promise.resolve(copyOld(text));
  }

  var toastTimer = null;
  function toast(text) {
    var t = document.querySelector(".slk-toast");
    if (!t) {
      t = document.createElement("div");
      t.className = "slk-toast";
      t.setAttribute("role", "status");
      document.body.appendChild(t);
    }
    t.textContent = text;
    t.classList.add("slk-show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove("slk-show"); }, 2500);
  }

  function setup() {
    var title = cfg.title || meta("og:title") || document.title;
    var emoji = cfg.emoji || "🔗";
    var url = cfg.url || (location.origin + location.pathname);
    var text = emoji + " " + title + "\n" + url;

    var style = document.createElement("style");
    style.textContent =
      ".slk-btn{font:inherit;font-size:17px;line-height:1.2;padding:8px 14px;border:2px solid #1a5fd0;" +
      "border-radius:999px;background:#fff;color:#1a5fd0;cursor:pointer;white-space:nowrap;}" +
      ".slk-btn:active{background:#e8effb;}" +
      ".slk-float{position:absolute;top:12px;right:12px;z-index:1000;box-shadow:0 1px 4px rgba(0,0,0,.15);}" +
      ".slk-toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:1001;" +
      "width:max-content;max-width:90vw;" +
      "background:rgba(0,0,0,.85);color:#fff;font-size:18px;padding:12px 18px;border-radius:10px;" +
      "opacity:0;pointer-events:none;transition:opacity .2s;}" +
      ".slk-toast.slk-show{opacity:1;}";
    document.head.appendChild(style);

    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "slk-btn";
    btn.textContent = "🔗 複製連結";
    btn.addEventListener("click", function () {
      copy(text).then(function (ok) {
        if (ok) {
          toast("已複製連結，可以貼到 LINE 給別人");
        } else {
          window.prompt("請長按下面的網址，複製後貼給別人", url);
        }
      });
    });

    var slot = document.getElementById("share-link");
    if (slot) {
      slot.appendChild(btn);
    } else {
      btn.className += " slk-float";
      document.body.appendChild(btn);
    }
  }

  if (document.body) setup();
  else document.addEventListener("DOMContentLoaded", setup);
})();
