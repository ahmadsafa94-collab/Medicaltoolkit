// Telegram's script only inside Telegram (owner, 20 Dec 2026: don't block the website's first render).
// Telegram opens a Mini App with its launch data in the address's #tgWebApp... part (its own script keeps it in
// sessionStorage across reloads, under the key read below); without it Telegram's script reports platform "unknown"
// and the app treats it as absent anyway, so the website skips it. Inside Telegram it is still written in here,
// synchronously, so it runs before theme.js / splash.js / app.js, which read window.Telegram at once.
(function () {
  var inTg = /tgWebApp(Data|Platform|Version)=/.test(location.hash + "&" + location.search);
  try { inTg = inTg || !!sessionStorage.getItem("__telegram__initParams"); } catch (e) {}
  window.MTK_IN_TELEGRAM = inTg;
  if (inTg) document.write('<script src="https://telegram.org/js/telegram-web-app.js"><\/script>');
})();
