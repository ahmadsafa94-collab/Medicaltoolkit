// medicaltoolkit.app's landing page. Telegram opens the Mini App with its launch data in the address's #tgWebApp...
// part: if the bot's app link points here, it goes straight on to the app (before anything is drawn).
(function () {
  if (/tgWebApp(Data|Platform|Version)=/.test(location.hash + "&" + location.search)) {
    location.replace("/webapp/" + location.search + location.hash);
  }
})();
