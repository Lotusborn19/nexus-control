package com.bytepet.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.webkit.WebSettings;
import android.webkit.WebView;

import org.json.JSONObject;

/** Keeps BYTE floating on top of every app, listening for "hey robot". */
public class PetService extends Service implements Bridge.Host, Ears.Callback {

    static volatile PetService instance;

    private WindowManager wm;
    private WebView web;
    private WindowManager.LayoutParams lp;
    private Bridge bridge;
    private Ears ears;
    private float density;
    private final Handler main = new Handler(Looper.getMainLooper());
    private float downX, downY;
    private boolean moved;

    @Override public IBinder onBind(Intent i) { return null; }

    @Override public int onStartCommand(Intent i, int flags, int id) {
        if (i != null && "STOP".equals(i.getAction())) { stopSelf(); }
        return START_NOT_STICKY;
    }

    @SuppressLint({"SetJavaScriptEnabled", "ClickableViewAccessibility"})
    @Override public void onCreate() {
        super.onCreate();
        goForeground();
        instance = this;
        density = getResources().getDisplayMetrics().density;
        wm = (WindowManager) getSystemService(WINDOW_SERVICE);

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setMediaPlaybackRequiresUserGesture(false);
        web.setBackgroundColor(Color.TRANSPARENT);
        web.setVerticalScrollBarEnabled(false);
        web.setHorizontalScrollBarEnabled(false);
        bridge = new Bridge(this, true, this);
        web.addJavascriptInterface(bridge, "AndroidBridge");
        web.loadUrl("file:///android_asset/byte-pet.html");

        lp = new WindowManager.LayoutParams(px(88), px(105),
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                        | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS
                        | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                PixelFormat.TRANSLUCENT);
        lp.gravity = Gravity.TOP | Gravity.START;
        wm.addView(web, lp);
        web.setOnTouchListener(this::onTouch);

        ears = new Ears(this, this);
        if (getSharedPreferences("byte", MODE_PRIVATE).getBoolean("wake", false)) ears.setWake(true);
    }

    private int px(float dp) { return Math.max(1, Math.round(dp * density)); }

    /** Touches are turned into screen coordinates and handed to BYTE's code. */
    private boolean onTouch(View v, MotionEvent e) {
        float rx = e.getRawX() / density, ry = e.getRawY() / density;
        switch (e.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                downX = rx; downY = ry; moved = false;
                break;
            case MotionEvent.ACTION_MOVE:
                if (!moved && Math.hypot(rx - downX, ry - downY) > 8) {
                    moved = true;
                    js("nativeDragStart(" + downX + "," + downY + ")");
                }
                if (moved) js("nativeDragMove(" + rx + "," + ry + ")");
                break;
            case MotionEvent.ACTION_UP:
                js(moved ? "nativeDragEnd()" : "nativeTap(" + rx + "," + ry + ")");
                break;
            case MotionEvent.ACTION_CANCEL:
                if (moved) js("nativeDragEnd()");
                break;
        }
        return true;
    }

    private void js(String code) {
        main.post(() -> { if (web != null) web.evaluateJavascript("try{" + code + "}catch(e){}", null); });
    }

    @Override public void setWindow(float x, float y, float w, float h) {
        main.post(() -> {
            if (web == null) return;
            lp.x = Math.round(x * density);
            lp.y = Math.round(y * density);
            lp.width = px(w);
            lp.height = px(h);
            try { wm.updateViewLayout(web, lp); } catch (Exception ignored) { }
        });
    }

    @Override public void listenOnce() { ears.listenOnce(); }

    void setWake(boolean on) { if (ears != null) ears.setWake(on); }

    @Override public void heard(String text, boolean direct) {
        if (!direct && bridge.isSpeaking()) return; // don't react to BYTE's own voice
        js("onHeard(" + JSONObject.quote(text) + "," + direct + ")");
    }

    @Override public void earState(String state) { js("nativeEarState(" + JSONObject.quote(state) + ")"); }

    private void goForeground() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("byte", "BYTE on screen", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        PendingIntent stop = PendingIntent.getService(this, 1, new Intent(this, PetService.class).setAction("STOP"), PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(this, "byte")
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle("BYTE is on your screen")
                .setContentText("Say \"hey robot\" or tap him")
                .setContentIntent(open)
                .addAction(new Notification.Action.Builder(Icon.createWithResource(this, R.drawable.ic_stat), "Stop", stop).build())
                .setOngoing(true)
                .build();
        if (Build.VERSION.SDK_INT >= 34) {
            boolean mic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
            int type = mic ? (ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE | ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
                           : ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE;
            startForeground(1, n, type);
        } else {
            startForeground(1, n);
        }
    }

    @Override public void onDestroy() {
        instance = null;
        if (ears != null) ears.destroy();
        if (bridge != null) bridge.shutdown();
        if (web != null) {
            try { wm.removeView(web); } catch (Exception ignored) { }
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
