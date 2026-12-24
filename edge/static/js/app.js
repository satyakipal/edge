/* Small helpers. Every page also works from its links and forms alone, apart from the tabs and dialogs. */
(function () {
  "use strict";
  document.documentElement.classList.add("js");

  function each(selector, fn, root) { Array.prototype.forEach.call((root || document).querySelectorAll(selector), fn); }

  document.addEventListener("DOMContentLoaded", function () {
    /* Tabs */
    var tabs = Array.prototype.slice.call(document.querySelectorAll("[data-tab]"));
    function openTab(index, remember) {
      if (index < 0 || index >= tabs.length) { return; }
      tabs.forEach(function (tab, i) {
        var on = i === index;
        tab.classList.toggle("active", on);
        tab.setAttribute("aria-selected", on ? "true" : "false");
        document.getElementById(tab.dataset.tab).hidden = !on;
      });
      each("[data-tab-text]", function (el) { el.textContent = "Tab " + (index + 1) + " of " + tabs.length; });
      each("[data-tab-step]", function (el) {
        var next = index + Number(el.dataset.tabStep);
        el.disabled = next < 0 || next >= tabs.length;
        el.onclick = function () { openTab(next, true); };
      });
      if (remember) { history.replaceState(null, "", "#" + tabs[index].dataset.tab); }
    }
    if (tabs.length) {
      tabs.forEach(function (tab, i) { tab.addEventListener("click", function () { openTab(i, true); }); });
      var wanted = tabs.findIndex(function (t) { return "#" + t.dataset.tab === location.hash; });
      openTab(Math.max(0, wanted), false);
      /* A field that stops the form from saving may sit in another tab. */
      each("form[data-tabs]", function (form) {
        form.addEventListener("invalid", function (e) {
          var panel = e.target.closest("[data-panel]");
          if (panel && panel.hidden) { openTab(tabs.findIndex(function (t) { return t.dataset.tab === panel.id; }), false); }
        }, true);
      });
    }

    /* Page Down and the arrow keys scroll the right pane without a click first */
    var pane = document.querySelector(".workspace-body");
    if (pane && !document.querySelector("[autofocus]")) { pane.focus({ preventScroll: true }); }

    /* Sizes in the Overview tab. Inline styles are blocked, so they arrive as data. */
    each("[data-h]", function (el) { el.style.height = el.dataset.h + "px"; });
    each("[data-w]", function (el) { el.style.width = el.dataset.w + "%"; });
    each("[data-x]", function (el) { el.style.left = el.dataset.x + "%"; });
    each("[data-hp]", function (el) { el.style.height = el.dataset.hp + "%"; });
    each("[data-grow]", function (el) { el.style.flexGrow = el.dataset.grow; });

    /* Which rows to keep */
    each("[data-picker]", function (box) {
      var ticks = box.querySelectorAll("[data-keep]"), head = box.querySelector("[data-toggle-all]");
      function count() {
        var n = 0;
        ticks.forEach(function (t) { n += t.checked ? 1 : 0; t.closest("tr").classList.toggle("off", !t.checked); });
        box.querySelector("[data-count]").textContent = n + " of " + ticks.length + " " + (box.dataset.countText || "will be saved. The rest are ignored.");
        if (head) { head.checked = n === ticks.length; head.indeterminate = n > 0 && n < ticks.length; }
      }
      ticks.forEach(function (t) { t.addEventListener("change", count); });
      if (head) {
        head.addEventListener("change", function () {
          var on = head.checked;
          ticks.forEach(function (t) { t.checked = on; });
          count();
        });
      }
      each("[data-all]", function (b) {
        b.addEventListener("click", function () {
          ticks.forEach(function (t) { t.checked = b.dataset.all === "1"; });
          count();
        });
      }, box);
      count();
    });

    /* Rows typed by hand */
    each("[data-rows]", function (box) {
      var body = box.querySelector("tbody"), next = body.rows.length;
      box.addEventListener("click", function (e) {
        if (e.target.closest("[data-remove-row]")) { e.target.closest("tr").remove(); }
        if (e.target.closest("[data-add-row]")) {
          var html = box.querySelector("template").innerHTML.replace(/__N__/g, String(next++));
          body.insertAdjacentHTML("beforeend", html);
          body.lastElementChild.querySelector("input:not([type=hidden])").focus();
        }
      });
    });

    /* Sub types follow the server type */
    each("[data-sub-types]", function (sub) {
      var type = document.getElementById(sub.dataset.for), all = JSON.parse(sub.dataset.subTypes);
      function fill() {
        var now = sub.value || sub.dataset.value || "";
        sub.replaceChildren(new Option("Not set", ""));
        (all[type.value] || []).forEach(function (v) { sub.add(new Option(v, v, false, v === now)); });
      }
      type.addEventListener("change", function () { sub.dataset.value = ""; fill(); });
      fill();
    });
    /* A template can suggest the type and sub type */
    each("[data-template-pick]", function (pick) {
      pick.addEventListener("change", function () {
        var chosen = pick.selectedOptions[0], type = document.getElementById("server_type"), sub = document.getElementById("sub_type");
        if (!chosen || !chosen.dataset.type) { return; }
        type.value = chosen.dataset.type;
        type.dispatchEvent(new Event("change"));
        sub.value = chosen.dataset.sub || "";
      });
    });

    /* Dialogs: download and email */
    each("[data-dialog]", function (button) {
      button.addEventListener("click", function () {
        var dialog = document.getElementById(button.dataset.dialog), form = dialog.querySelector("form");
        form.action = button.dataset.action;
        dialog.querySelector("[data-host]").textContent = button.dataset.hostName;
        var subject = dialog.querySelector("[name=subject]");
        if (subject) { subject.value = "Server details: " + button.dataset.hostName; }
        dialog.showModal();
      });
    });
    each("dialog [data-close]", function (b) { b.addEventListener("click", function () { b.closest("dialog").close(); }); });
    each("dialog form[data-download]", function (f) {
      f.addEventListener("submit", function () { setTimeout(function () { f.closest("dialog").close(); }, 300); });
    });

    /* A file that is too large is refused before it is sent */
    each("[data-max-mb]", function (input) {
      input.addEventListener("change", function () {
        var file = input.files[0], large = file && file.size > Number(input.dataset.maxMb) * 1048576;
        input.setCustomValidity(large ? "This file is too large. Files can be up to " + input.dataset.maxMb + " MB." : "");
        input.reportValidity();
        var name = input.form.querySelector("[name=name]");
        if (file && name && !name.value) { name.value = file.name.replace(/\.[^.]+$/, ""); }
      });
    });

    /* Copy a table, to paste in Excel, Word or an email. Works without https, where the clipboard API is missing. */
    each("[data-copy-table]", function (b) {
      var label = b.textContent;
      b.addEventListener("click", function () {
        var copy = document.getElementById(b.dataset.copyTable).cloneNode(true), area = document.createElement("div");
        copy.removeAttribute("id");
        copy.border = "1";
        each("[aria-hidden]", function (el) { el.remove(); }, copy);
        each("a", function (el) { el.replaceWith(document.createTextNode(el.textContent)); }, copy);
        area.className = "copy-area";
        area.appendChild(copy);
        document.body.appendChild(area);
        var range = document.createRange(), selection = window.getSelection();
        range.selectNode(copy);
        selection.removeAllRanges();
        selection.addRange(range);
        var done = document.execCommand("copy");
        selection.removeAllRanges();
        area.remove();
        b.textContent = done ? "Copied" : "Could not copy";
        setTimeout(function () { b.textContent = label; }, 2000);
      });
    });

    /* Asking twice, waiting, and choosing without a button */
    each("form[data-confirm]", function (f) {
      f.addEventListener("submit", function (e) { if (!window.confirm(f.dataset.confirm)) { e.preventDefault(); e.stopImmediatePropagation(); } });
    });
    each("form[data-busy]", function (f) {
      f.addEventListener("submit", function () {
        var b = f.querySelector("[type=submit]");
        b.textContent = f.dataset.busy;
        setTimeout(function () { b.disabled = true; }, 0);
      });
    });
    each("[data-auto-submit]", function (el) { el.addEventListener("change", function () { el.form.submit(); }); });
    each("[data-rename]", function (b) {
      b.addEventListener("click", function () {
        var row = b.closest("tr");
        row.querySelectorAll("[data-plain]").forEach(function (x) { x.hidden = !x.hidden; });
        row.querySelectorAll("[data-editing]").forEach(function (x) { x.hidden = !x.hidden; });
        var input = row.querySelector("[data-editing] input[name=new]");
        if (input && !input.closest("[data-editing]").hidden) { input.focus(); input.select(); }
      });
    });
    each("details.usermenu", function (d) {
      document.addEventListener("click", function (e) { if (!d.contains(e.target)) { d.open = false; } });
    });
  });
  /* Coming back with the Back button: buttons left disabled by data-busy work again. */
  window.addEventListener("pageshow", function (e) { if (e.persisted) { location.reload(); } });
})();
