package com.bytepet.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;

import org.json.JSONObject;

import java.util.ArrayList;

/** The app screen: chat, settings, and the "Float over apps" button. */
public class MainActivity extends Activity implements Bridge.Host, Ears.Callback {

    private WebView web;
    private Bridge bridge;
    private Ears ears;

    @SuppressLint("SetJavaScriptEnabled")
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        setContentView(web);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setMediaPlaybackRequiresUserGesture(false);
        web.setBackgroundColor(Color.parseColor("#05080a"));
        web.setWebChromeClient(new WebChromeClient());
        bridge = new Bridge(this, false, this);
        web.addJavascriptInterface(bridge, "AndroidBridge");
        web.loadUrl("file:///android_asset/byte-pet.html");
        ears = new Ears(this, this);

        ArrayList<String> need = new ArrayList<>();
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
            need.add(Manifest.permission.RECORD_AUDIO);
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED)
            need.add("android.permission.POST_NOTIFICATIONS");
        if (!need.isEmpty()) requestPermissions(need.toArray(new String[0]), 1);
    }

    @Override public void setWindow(float x, float y, float w, float h) { /* full-screen here */ }

    @Override public void listenOnce() { ears.listenOnce(); }

    @Override public void heard(String text, boolean direct) {
        runOnUiThread(() -> web.evaluateJavascript("onHeard(" + JSONObject.quote(text) + "," + direct + ")", null));
    }

    @Override public void earState(String st) {
        runOnUiThread(() -> web.evaluateJavascript("nativeEarState(" + JSONObject.quote(st) + ")", null));
    }

    @Override protected void onDestroy() {
        ears.destroy();
        bridge.shutdown();
        web.destroy();
        super.onDestroy();
    }
}
