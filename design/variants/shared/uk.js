/* Украинский для макетов (?lang=uk): заменяет русские тексты по словарю. Нужен, чтобы проверить, что длинные строки помещаются. */
window.UKT = function (dict) {
  if (new URLSearchParams(location.search).get("lang") !== "uk") return;
  document.documentElement.lang = "uk";
  var keys = Object.keys(dict).sort(function (a, b) { return b.length - a.length; });
  var tr = function (s) { keys.forEach(function (k) { if (s.indexOf(k) >= 0) s = s.split(k).join(dict[k]); }); return s; };
  var w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), n;
  while ((n = w.nextNode())) if (n.parentNode.nodeName !== "SCRIPT" && /[а-яё]/i.test(n.data)) n.data = tr(n.data);
  document.querySelectorAll("[aria-label],[placeholder]").forEach(function (e) { ["aria-label", "placeholder"].forEach(function (a) { if (e.hasAttribute(a)) e.setAttribute(a, tr(e.getAttribute(a))); }); });
};
