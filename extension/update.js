(function () {
  "use strict";
  var btn = document.getElementById("go");
  var log = document.getElementById("log");
  var err = document.getElementById("err");
  var NAME = /^[A-Za-z0-9_.-]+$/;
  var NEED = ["manifest.json", "background.js", "popup.js", "popup.html", "content.js"];
  var LBL_PICK = "ফোল্ডার বাছুন ও আপডেট করুন";
  var LBL_GO = "আপডেট শুরু করুন";

  function idb() {
    return new Promise(function (res, rej) {
      var r = indexedDB.open("otpupd", 1);
      r.onupgradeneeded = function () { r.result.createObjectStore("h"); };
      r.onsuccess = function () { res(r.result); };
      r.onerror = function () { rej(r.error); };
    });
  }
  function getH() {
    return idb().then(function (db) {
      return new Promise(function (res) {
        var q = db.transaction("h").objectStore("h").get("dir");
        q.onsuccess = function () { res(q.result || null); };
        q.onerror = function () { res(null); };
      });
    }).catch(function () { return null; });
  }
  function setH(h) {
    return idb().then(function (db) {
      return new Promise(function (res, rej) {
        var tx = db.transaction("h", "readwrite");
        if (h) tx.objectStore("h").put(h, "dir"); else tx.objectStore("h").delete("dir");
        tx.oncomplete = function () { res(); };
        tx.onerror = function () { rej(tx.error); };
      });
    });
  }
  function step(t) { log.textContent += t + "\n"; }
  function folderErr(t) { var e = new Error(t); e.folder = true; return e; }

  async function checkFolder(dir) {
    var txt = "";
    try {
      var fh = await dir.getFileHandle("manifest.json");
      txt = await (await fh.getFile()).text();
    } catch (e) {
      throw folderErr("এটা এক্সটেনশনের ফোল্ডার না (manifest.json নেই)। যে ফোল্ডার Load unpacked করেছেন সেটাই বাছুন।");
    }
    var j = {};
    try { j = JSON.parse(txt); } catch (e) {}
    if (j.name !== "OTP Dashboard helper") throw folderErr("এটা OTP Dashboard এক্সটেনশনের ফোল্ডার না।");
  }
  async function put(dir, name, text) {
    var fh = await dir.getFileHandle(name, { create: true });
    var w = await fh.createWritable();
    await w.write(text);
    await w.close();
  }

  async function run() {
    err.textContent = "";
    log.textContent = "";
    btn.disabled = true;
    var stored = null;
    try {
      var dir = await getH();
      stored = dir;
      if (!dir) {
        if (!window.showDirectoryPicker) throw new Error("এই ব্রাউজারে ফোল্ডার বাছা যায় না। Chrome বা Edge ব্যবহার করুন।");
        dir = await window.showDirectoryPicker({ mode: "readwrite", id: "otpext" });
        await checkFolder(dir);
        await setH(dir);
      } else {
        var perm = await dir.queryPermission({ mode: "readwrite" });
        if (perm !== "granted") perm = await dir.requestPermission({ mode: "readwrite" });
        if (perm !== "granted") throw new Error("ফোল্ডারে লেখার অনুমতি দেওয়া হয়নি।");
        await checkFolder(dir);
      }
      step("নতুন ফাইল আনা হচ্ছে…");
      var r = await chrome.runtime.sendMessage({ type: "files" });
      if (!r || r.status === 0) throw new Error("ড্যাশবোর্ড সার্ভারে পৌঁছানো যায়নি।");
      if (r.status === 401) throw new Error("আগে এক্সটেনশন আইকনে চেপে আনলক করুন, তারপর আবার চেষ্টা করুন।");
      if (r.status === 429) throw new Error("একটু পরে আবার চেষ্টা করুন।");
      if (!r.ok || !r.data || !r.data.files) throw new Error((r.data && r.data.error) || "ফাইল আনা যায়নি।");
      var files = r.data.files;
      var names = Object.keys(files);
      if (names.length > 30) throw new Error("ফাইলের সংখ্যা সন্দেহজনক, থামানো হলো।");
      names.forEach(function (n) {
        if (!NAME.test(n) || typeof files[n] !== "string" || files[n].length > 400000) throw new Error("ফাইল ঠিক নেই: " + n);
      });
      NEED.forEach(function (n) {
        if (!files[n]) throw new Error("দরকারি ফাইল আসেনি: " + n);
      });
      try { JSON.parse(files["manifest.json"]); } catch (e) { throw new Error("manifest.json ঠিক নেই, থামানো হলো।"); }
      step("ফাইল আনা হয়েছে ✓");
      step("ফোল্ডারে লেখা হচ্ছে…");
      for (var i = 0; i < names.length; i++) {
        if (names[i] !== "manifest.json") await put(dir, names[i], files[names[i]]);
      }
      await put(dir, "manifest.json", files["manifest.json"]);
      step("লেখা হয়েছে ✓");
      step("এক্সটেনশন রিলোড হচ্ছে…");
      setTimeout(function () { chrome.runtime.reload(); }, 800);
    } catch (e) {
      if (e && e.name === "AbortError") err.textContent = "বাতিল করা হয়েছে।";
      else err.textContent = (e && e.message) || "আপডেট হয়নি।";
      if (e && e.folder && stored) { try { await setH(null); } catch (x) {} btn.textContent = LBL_PICK; }
      btn.disabled = false;
    }
  }

  btn.addEventListener("click", run);
  getH().then(function (h) {
    btn.textContent = h ? LBL_GO : LBL_PICK;
    btn.disabled = false;
  });
})();
