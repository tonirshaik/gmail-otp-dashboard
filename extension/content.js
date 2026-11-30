(function () {
  "use strict";
  if (location.protocol !== "https:" || location.origin === "@@ORIGIN@@") return;
  var isTop = window.top === window;

  var CODE_RX = /otp|one.?time|verif|2fa|mfa|token|passcode|security.?code|auth.?code|login.?code|confirm.?code|\bpin\b|\bcode\b|কোড/i;
  var BAD_RX = /zip|postal|promo|coupon|voucher|search|captcha|referral|gift|discount|card|cvv|cvc|address|country|invite/i;
  var CODE_OK = /^[A-Za-z0-9]{3,12}$/;
  var setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;

  var timer = null, tries = 0, quit = false, busy = false, obs = null, deb = null;

  function visible(el) {
    var r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    var cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none";
  }
  function usable(el) {
    return /^(text|tel|number)$/.test(el.type) && !el.disabled && !el.readOnly && visible(el);
  }
  function labelText(el) {
    var t = "";
    try {
      t = Array.prototype.map.call(el.labels || [], function (l) { return l.textContent; }).join(" ");
    } catch (e) {}
    return [el.name, el.id, el.placeholder, el.getAttribute("aria-label"), t].join(" ");
  }
  function shadowOf(el) {
    try {
      if (chrome.dom && chrome.dom.openOrClosedShadowRoot) return chrome.dom.openOrClosedShadowRoot(el);
    } catch (e) {}
    return el.shadowRoot || null;
  }
  function allInputs() {
    var out = [], seen = 0;
    (function walk(root, depth) {
      if (depth > 6 || seen > 6000) return;
      var els;
      try { els = root.querySelectorAll("*"); } catch (e) { return; }
      for (var i = 0; i < els.length; i++) {
        var el = els[i];
        seen++;
        if (el.tagName === "INPUT") out.push(el);
        var sr = shadowOf(el);
        if (sr) walk(sr, depth + 1);
      }
    })(document, 0);
    return out;
  }
  var SLD = { co: 1, com: 1, org: 1, net: 1, gov: 1, edu: 1, ac: 1, or: 1, ne: 1 };
  function baseDomain(h) {
    var p = String(h || "").toLowerCase().split(".").filter(Boolean);
    if (p.length < 2) return p.join(".");
    var n = (p.length >= 3 && SLD[p[p.length - 2]] && p[p.length - 1].length === 2) ? 3 : 2;
    return p.slice(-n).join(".");
  }
  function topHint() {
    return new Promise(function (res) {
      try {
        chrome.runtime.sendMessage({ type: "tophint" }, function (r) {
          void chrome.runtime.lastError;
          res(r || null);
        });
      } catch (e) { res(null); }
    });
  }
  function findTargets() {
    var all = allInputs().filter(usable);
    var boxes = all.filter(function (e) { return e.maxLength === 1; });
    if (boxes.length >= 4 && boxes.length <= 10) return { multi: boxes };
    for (var i = 0; i < all.length; i++) {
      var e = all[i];
      if (e.maxLength > 10) continue;
      var ac = (e.getAttribute("autocomplete") || "").toLowerCase();
      var t = labelText(e);
      if (ac === "one-time-code" || (CODE_RX.test(t) && !BAD_RX.test(t))) return { single: e };
    }
    return null;
  }
  function setVal(el, v) {
    setter.call(el, v);
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
  }
  function isEmpty(t) {
    return t.multi ? t.multi.every(function (e) { return !e.value; }) : !t.single.value;
  }
  function fill(t, code, force) {
    if (!force && !isEmpty(t)) return false;
    if (t.multi) {
      if (code.length > t.multi.length) return false;
      t.multi.forEach(function (e, i) { setVal(e, code.charAt(i)); });
      return true;
    }
    if (t.single.maxLength > 0 && code.length > t.single.maxLength) return false;
    setVal(t.single, code);
    return true;
  }

  function pageEmail() {
    if (!/(^|\.)google\.com$/.test(location.hostname)) return sentEmail();
    var found = {}, i;
    var els = document.querySelectorAll("[data-email],[data-identifier]");
    for (i = 0; i < els.length; i++) {
      var v = (els[i].getAttribute("data-email") || els[i].getAttribute("data-identifier") || "").toLowerCase();
      if (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v)) found[v] = 1;
    }
    if (!Object.keys(found).length) {
      var m = (document.body.innerText || "").match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g) || [];
      for (i = 0; i < m.length; i++) found[m[i].toLowerCase()] = 1;
    }
    var k = Object.keys(found);
    return k.length === 1 ? k[0] : "";
  }
  function sentEmail() {
    var t = "";
    try { t = (document.body.innerText || "").slice(0, 8000); } catch (e) {}
    var m = t.match(/(?:sent|emailed|send)[^\n]{0,100}?\b(?:to|at)\s+([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})/i);
    return m ? m[1].toLowerCase() : "";
  }
  function pageKind() {
    if (sentEmail()) return "email";
    var t = "";
    try { t = (document.body.innerText || "").slice(0, 6000).toLowerCase(); } catch (e) {}
    var tfa = /authenticator|authentication app|two[- ]?factor|\b2fa\b|totp|অথেনটিকেটর|অথেন্টিকেটর/.test(t);
    var mail = /check your (e-?mail|inbox)|(sent|emailed)[^.\n]{0,60}(e-?mail|inbox)|(e-?mail|inbox)[^.\n]{0,40}(code|otp)|ইমেইল|ইমেল/.test(t);
    if (tfa && !mail) return "tfa";
    if (mail && !tfa) return "email";
    return "full";
  }
  function stop(finish) {
    if (timer) { clearInterval(timer); timer = null; }
    if (finish) {
      quit = true;
      if (obs) obs.disconnect();
    }
  }
  async function ask() {
    var topH = null;
    if (!isTop) topH = await topHint();
    return new Promise(function (res) {
      try {
        var h = pageEmail() || (topH && topH.email) || "", k = pageKind();
        if (k === "full" && topH && topH.kind) k = topH.kind;
        if (!h) { if (k === "email") { res(null); return; } k = "tfa"; }
        chrome.runtime.sendMessage({ type: "get", mode: k, hint: h }, function (r) {
          void chrome.runtime.lastError;
          res(r);
        });
      } catch (e) { res(null); }
    });
  }
  function pageHay() {
    var h = "";
    try { h = (document.body.innerText || "").slice(0, 8000); } catch (e) {}
    try {
      Array.prototype.forEach.call(document.querySelectorAll("input"), function (i) {
        if (i.type !== "password" && i.value && i.value.length < 100) h += " " + i.value;
      });
    } catch (e) {}
    return h.toLowerCase();
  }
  function pickTfa(list) {
    if (list.length === 1) return list[0];
    var hay = pageHay();
    var hit = list.filter(function (x) {
      var l = String(x.label || "").trim().toLowerCase();
      return l.length >= 3 && hay.indexOf(l) >= 0;
    });
    hit = hit.filter(function (a) {
      var al = String(a.label).trim().toLowerCase();
      return !hit.some(function (b) {
        var bl = String(b.label).trim().toLowerCase();
        return bl !== al && bl.indexOf(al) >= 0;
      });
    });
    return hit.length === 1 ? hit[0] : null;
  }
  async function tick() {
    if (busy || quit) return;
    var t = findTargets();
    if (!t) return;
    if (!isEmpty(t)) return;   // ext_fill_v2: ঘরে আগেই কিছু লেখা থাকলে সার্ভারে জিজ্ঞেস করবে না
    busy = true;
    try {
      var r = await ask();
      if (!r) return;
      if (r.status === 401) { stop(true); return; }
      if (!r.ok) return;
      var d = r.data || {};
      var code = "";
      if (d.email && !d.email.expired && d.email.confidence === "high") code = d.email.code;
      else if (d.tfa && d.tfa.length && pickTfa(d.tfa)) {
        var x = pickTfa(d.tfa);   // ext_fill_v2: মেয়াদ ৩ সেকেন্ডের কম থাকলে পরের কোড বসাবে
        code = (x.remaining_ms != null && x.remaining_ms < 3000 && x.next_code) ? x.next_code : x.code;
      }
      if (code && CODE_OK.test(code) && fill(t, code, false)) stop(true);
    } finally {
      busy = false;
    }
  }
  function start() {
    if (timer || quit) return;
    if (!findTargets()) return;
    tries = 0;
    tick();
    timer = setInterval(function () {
      tries++;
      if (tries > 29) { stop(true); return; }
      tick();
    }, 4000);
  }

  chrome.runtime.onMessage.addListener(function (m, s, send) {
    if (!m) return;
    if (m.type === "hint") {
      if (isTop) send({ email: pageEmail(), kind: pageKind() });
      return;
    }
    if (m.type === "email") {
      var tb = findTargets();
      if (tb) {
        if (isTop) { send({ email: pageEmail(), kind: pageKind(), box: true }); return; }
        topHint().then(function (th) {
          th = th || {};
          var k = pageKind();
          send({ email: pageEmail() || th.email || "", kind: k === "full" ? (th.kind || k) : k, box: true });
        });
        return true;
      }
      if (isTop) {
        var r0 = { email: pageEmail(), kind: pageKind(), box: false };
        setTimeout(function () { try { send(r0); } catch (e) {} }, 300);
        return true;
      }
      return;
    }
    if (m.type === "fill" && typeof m.code === "string" && CODE_OK.test(m.code)) {
      var t = findTargets();
      var allowed = isTop || (typeof m.host === "string" && baseDomain(m.host) === baseDomain(location.hostname));
      if (t && allowed && fill(t, m.code, true)) { send({ ok: true }); return; }
      if (isTop) {
        setTimeout(function () { try { send({ ok: false }); } catch (e) {} }, 300);
        return true;
      }
    }
  });

  obs = new MutationObserver(function () {
    clearTimeout(deb);
    deb = setTimeout(start, 600);
  });
  obs.observe(document.documentElement, { childList: true, subtree: true });
  start();
  var probes = 0;
  var probe = setInterval(function () {
    probes++;
    if (quit || timer || probes > 40) { clearInterval(probe); return; }
    start();
  }, 3000);
})();
