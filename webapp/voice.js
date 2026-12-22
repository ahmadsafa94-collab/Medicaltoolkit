// Voice for patient cases (case_voice.py): loaded by app.js only for the admin while it is a private trial.
// The recording is turned into 16 kHz WAV here, so it doesn't matter what format the phone records in.
window.CaseVoice = (() => {
  const MAX_SECONDS = 38;
  const RATE = 16000;
  const HOLD_MS = 500;              // held longer than this: letting go ends it; a quick tap: the next tap ends it
  const SILENCE = "data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQIAAAAAAA==";
  const player = new Audio();
  let muted = false;
  try { muted = localStorage.getItem("mtk_case_mute") === "1"; } catch (_) { /* private browsing */ }
  let recording = null;             // {recorder, stream, chunks, timer, startedAt}
  let starting = false;
  let playToken = 0;
  let bar = null;                   // this case's controls: {caseId, english, mic, note, cost, input}

  const say = (text, isError) => {
    if (!bar) return;
    bar.note.textContent = text;
    bar.note.classList.toggle("error-text", !!isError);
  };

  // A phone only lets a page play sound that a tap started; after one play in a tap, the same player may go on.
  function unlock() {
    if (player.dataset.ready) return;
    player.dataset.ready = "1";
    player.src = SILENCE;
    player.play().catch(() => { delete player.dataset.ready; });
  }

  async function call(path, opts) {
    const res = await fetch(path, Object.assign({}, opts, { headers: Object.assign({}, authHeaders(), (opts && opts.headers) || {}) }));
    if (!res.ok) {
      let detail = null;
      try { detail = (await res.json()).detail; } catch (_) { /* no body */ }
      throw new Error(typeof detail === "string" ? detail : `Request failed (${res.status})`);
    }
    const spent = parseFloat(res.headers.get("X-Voice-Cost") || "");
    if (bar && spent > 0) bar.cost.textContent = `Voice cost of this case: $${spent.toFixed(3)}`;
    return res;
  }

  async function play(caseId, index) {
    const token = ++playToken;
    player.pause();
    try {
      const res = await call(`/api/cases/${caseId}/say/${index}`);
      const sound = URL.createObjectURL(new Blob([await res.arrayBuffer()], { type: "audio/mpeg" }));
      if (token !== playToken || !bar || bar.caseId !== caseId) return URL.revokeObjectURL(sound);
      const old = player.src;
      player.src = sound;
      if (old.startsWith("blob:")) URL.revokeObjectURL(old);
      await player.play();
    } catch (e) {
      if (token !== playToken) return;
      if (e.name === "NotAllowedError") say("Tap the speaker next to the answer to hear it.");
      else if (e.name !== "AbortError") say(e.message, true);
    }
  }

  function stopPlaying() { playToken++; player.pause(); }

  // The speaker button next to each of the patient's lines.
  function decorate(thread) {
    thread.querySelectorAll(".case-patient:not(.case-typing)").forEach((el) => {
      if (el.querySelector(".case-say")) return;
      const index = [...thread.children].indexOf(el);     // 0 is the opening, then the messages in order
      const b = document.createElement("button");
      b.className = "case-say";
      b.type = "button";
      b.setAttribute("aria-label", "Hear this answer");
      b.innerHTML = ic("volume");
      b.addEventListener("click", () => { unlock(); play(bar.caseId, index); });
      el.querySelector(".case-who").appendChild(b);
    });
  }

  function answered(thread, isPatient) {
    if (!bar || !bar.english) return;
    decorate(thread);
    if (isPatient && !muted && !recording) play(bar.caseId, thread.children.length - 1);
  }

  function wav(samples) {
    const out = new DataView(new ArrayBuffer(44 + samples.length * 2));
    const text = (at, s) => [...s].forEach((c, i) => out.setUint8(at + i, c.charCodeAt(0)));
    text(0, "RIFF"); out.setUint32(4, 36 + samples.length * 2, true); text(8, "WAVEfmt ");
    out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, 1, true);
    out.setUint32(24, RATE, true); out.setUint32(28, RATE * 2, true); out.setUint16(32, 2, true); out.setUint16(34, 16, true);
    text(36, "data"); out.setUint32(40, samples.length * 2, true);
    samples.forEach((v, i) => out.setInt16(44 + i * 2, Math.max(-1, Math.min(1, v)) * 32767, true));
    return new Blob([out.buffer], { type: "audio/wav" });
  }

  async function toWav(blob) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    const ctx = new Ctx();
    try {
      const sound = await ctx.decodeAudioData(await blob.arrayBuffer());
      const length = Math.min(Math.ceil(sound.duration * RATE), RATE * (MAX_SECONDS + 1));
      const off = new OfflineAudioContext(1, Math.max(1, length), RATE);
      const src = off.createBufferSource();
      src.buffer = sound;
      src.connect(off.destination);
      src.start();
      return wav((await off.startRendering()).getChannelData(0));
    } finally {
      ctx.close();
    }
  }

  const MIC_ERRORS = {
    NotAllowedError: "The microphone is blocked. Allow it for this app in your phone's settings, or type instead.",
    NotFoundError: "No microphone was found. You can type instead.",
    NotReadableError: "Another app is using the microphone. Close it and try again.",
  };

  async function start() {
    if (recording || starting || caseBusy || !bar) return;
    if (!navigator.mediaDevices || !window.MediaRecorder) return say("Recording isn't possible here. Open medicaltoolkit.app in your browser, or type instead.", true);
    const mine = bar;
    starting = true;
    stopPlaying();
    unlock();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (e) {
      starting = false;
      return say(MIC_ERRORS[e.name] || "The microphone couldn't be opened. You can type instead.", true);
    }
    starting = false;
    if (bar !== mine || !mine.mic.isConnected) return stream.getTracks().forEach((t) => t.stop());
    const recorder = new MediaRecorder(stream);
    const rec = recording = { recorder, stream, chunks: [], startedAt: Date.now() };
    recorder.addEventListener("dataavailable", (e) => rec.chunks.push(e.data));
    recorder.addEventListener("stop", () => finish(rec, mine));
    recorder.start();
    mine.mic.classList.add("is-on");
    mine.mic.setAttribute("aria-label", "Stop recording");
    say("Listening… tap again, or let go, when you've finished.");
    rec.timer = setInterval(() => {
      if (!mine.mic.isConnected) { rec.dropped = true; stop(); }          // the case was closed
      else if (Date.now() - rec.startedAt > MAX_SECONDS * 1000) stop();
    }, 300);
  }

  function stop() {
    if (recording && recording.recorder.state !== "inactive") recording.recorder.stop();
  }

  async function finish(rec, mine) {
    clearInterval(rec.timer);
    rec.stream.getTracks().forEach((t) => t.stop());
    recording = null;
    mine.mic.classList.remove("is-on");
    mine.mic.setAttribute("aria-label", "Speak to the patient");
    if (rec.dropped || bar !== mine || !mine.mic.isConnected) return;
    mine.mic.disabled = true;
    say("Writing down what you said…");
    try {
      const body = await toWav(new Blob(rec.chunks, { type: rec.recorder.mimeType }));
      const out = await (await call(`/api/cases/${mine.caseId}/hear`, { method: "POST", headers: { "Content-Type": "audio/wav" }, body })).json();
      if (bar !== mine) return;
      const before = mine.input.value.trim();
      mine.input.value = (before ? before + " " : "") + out.text;
      mine.input.dispatchEvent(new Event("input"));
      say("Check the text, fix anything misheard, then send.");
    } catch (e) {
      if (bar === mine) say(e.name === "EncodingError" ? "Nothing was recorded. Try again." : e.message, true);
    } finally {
      mine.mic.disabled = caseTurnsUsedUp();
    }
  }

  const caseTurnsUsedUp = () => document.getElementById("case-send") ? document.getElementById("case-send").disabled : true;

  function attach(c, state) {
    stopPlaying();
    bar = null;
    if (c.finished) return;
    const row = document.querySelector("#book-panel .case-input-row");
    const thread = document.getElementById("case-thread");
    const box = document.createElement("div");
    box.className = "case-voice";
    row.after(box);
    const english = !c.language || c.language === "English";
    if (state === "setup" || !english) {
      box.innerHTML = `<p class="muted">${ic("mic")} ${state === "setup"
        ? "Voice trial (admin only): add GOOGLE_SPEECH_KEY on Railway to switch it on."
        : "The voice trial is English only. Set AI answers to English in your profile and start a new case."}</p>`;
      return;
    }
    const mic = document.createElement("button");
    mic.id = "case-mic";
    mic.type = "button";
    mic.className = "btn secondary case-mic";
    mic.setAttribute("aria-label", "Speak to the patient");
    mic.innerHTML = ic("mic");
    row.insertBefore(mic, document.getElementById("case-send"));
    box.innerHTML = `<p id="case-voice-note" class="muted" role="status">Tap the microphone and talk to the patient, or hold it while you speak.</p>
      <div class="case-voice-foot"><label><input type="checkbox" id="case-voice-auto" ${muted ? "" : "checked"} /> Read answers aloud</label>
      <span class="muted" id="case-voice-cost"></span></div>
      <p class="muted case-voice-ai">Trial, admin only. The patient's voice is made by AI; recordings aren't kept.</p>`;
    bar = { caseId: c.id, english, mic, input: document.getElementById("case-input"),
            note: document.getElementById("case-voice-note"), cost: document.getElementById("case-voice-cost") };
    mic.disabled = caseTurnsUsedUp();
    bar.input.placeholder = "Speak or type";
    document.getElementById("case-voice-auto").addEventListener("change", (e) => {
      muted = !e.target.checked;
      if (muted) stopPlaying();
      try { localStorage.setItem("mtk_case_mute", muted ? "1" : "0"); } catch (_) { /* private browsing */ }
    });
    let downAt = 0;
    mic.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      if (recording) { downAt = 0; return stop(); }
      downAt = Date.now();
      try { mic.setPointerCapture(e.pointerId); } catch (_) { /* a made-up event */ }
      start();
    });
    const up = () => {
      if (downAt && Date.now() - downAt > HOLD_MS && recording && Date.now() - recording.startedAt > HOLD_MS) stop();
      downAt = 0;
    };
    mic.addEventListener("pointerup", up);
    mic.addEventListener("pointercancel", up);
    mic.addEventListener("contextmenu", (e) => e.preventDefault());     // a long press on Android
    mic.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      e.preventDefault();
      if (!e.repeat) (recording ? stop() : start());
    });
    decorate(thread);
    if (!c.messages.length && !muted) play(c.id, 0);
  }

  function close() { stopPlaying(); if (recording) { recording.dropped = true; stop(); } bar = null; }

  return { attach, answered, close, stopPlaying };
})();
