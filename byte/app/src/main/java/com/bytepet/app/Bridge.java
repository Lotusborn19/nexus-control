package com.bytepet.app;

import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.provider.AlarmClock;
import android.provider.Settings;
import android.speech.tts.TextToSpeech;
import android.util.DisplayMetrics;
import android.webkit.JavascriptInterface;

import java.util.Locale;

/** The functions BYTE's web code can call on the phone (window.AndroidBridge in JavaScript). */
public class Bridge {

    public interface Host {
        void setWindow(float x, float y, float w, float h);
        void listenOnce();
    }

    private final Context ctx;
    private final boolean overlay;
    private final Host host;
    private TextToSpeech tts;
    private volatile boolean ttsReady = false;

    public Bridge(Context ctx, boolean overlay, Host host) {
        this.ctx = ctx;
        this.overlay = overlay;
        this.host = host;
        tts = new TextToSpeech(ctx, status -> {
            if (status == TextToSpeech.SUCCESS && tts != null) {
                tts.setLanguage(Locale.US);
                tts.setPitch(1.3f);
                ttsReady = true;
            }
        });
    }

    public boolean isSpeaking() { return tts != null && tts.isSpeaking(); }

    public void shutdown() {
        if (tts != null) { tts.shutdown(); tts = null; }
    }

    @JavascriptInterface public boolean isOverlay() { return overlay; }

    @JavascriptInterface public float screenW() {
        DisplayMetrics dm = ctx.getResources().getDisplayMetrics();
        return dm.widthPixels / dm.density;
    }

    @JavascriptInterface public float screenH() {
        DisplayMetrics dm = ctx.getResources().getDisplayMetrics();
        return dm.heightPixels / dm.density;
    }

    @JavascriptInterface public void setWindow(float x, float y, float w, float h) { host.setWindow(x, y, w, h); }

    @JavascriptInterface public void listenOnce() { host.listenOnce(); }

    @JavascriptInterface public void speak(String text) {
        if (ttsReady && tts != null) tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "byte");
    }

    /** Sets a real alarm in the phone's Clock app. */
    @JavascriptInterface public String setAlarm(int hour, int minute, String label) {
        Intent i = new Intent(AlarmClock.ACTION_SET_ALARM)
                .putExtra(AlarmClock.EXTRA_HOUR, hour)
                .putExtra(AlarmClock.EXTRA_MINUTES, minute)
                .putExtra(AlarmClock.EXTRA_MESSAGE, label == null ? "BYTE alarm" : label)
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true);
        return launch(i);
    }

    /** Starts a real timer in the phone's Clock app. */
    @JavascriptInterface public String setTimer(int seconds, String label) {
        Intent i = new Intent(AlarmClock.ACTION_SET_TIMER)
                .putExtra(AlarmClock.EXTRA_LENGTH, Math.max(1, Math.min(86400, seconds)))
                .putExtra(AlarmClock.EXTRA_MESSAGE, label == null ? "BYTE timer" : label)
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true);
        return launch(i);
    }

    @JavascriptInterface public String openLink(String url) {
        if (url == null || !(url.startsWith("https://") || url.startsWith("http://"))) return "blocked";
        return launch(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
    }

    @JavascriptInterface public void setWake(boolean on) {
        ctx.getSharedPreferences("byte", Context.MODE_PRIVATE).edit().putBoolean("wake", on).apply();
        PetService svc = PetService.instance;
        if (svc != null) svc.setWake(on);
    }

    @JavascriptInterface public String startOverlay() {
        if (!Settings.canDrawOverlays(ctx)) {
            launch(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + ctx.getPackageName())));
            return "need_permission";
        }
        ctx.startForegroundService(new Intent(ctx, PetService.class));
        return "ok";
    }

    @JavascriptInterface public void stopOverlay() { ctx.stopService(new Intent(ctx, PetService.class)); }

    @JavascriptInterface public boolean overlayRunning() { return PetService.instance != null; }

    private String launch(Intent i) {
        try {
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(i);
            return "ok";
        } catch (Exception e) {
            return "error: " + e.getMessage();
        }
    }
}
