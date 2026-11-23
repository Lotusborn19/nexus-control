package com.bytepet.app;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;

import java.util.ArrayList;

/** Listens with the phone's speech recognizer: a loop for "hey robot", or one phrase when BYTE is tapped. */
public class Ears {

    public interface Callback {
        void heard(String text, boolean direct);
        void earState(String state);
    }

    private final Context ctx;
    private final Callback cb;
    private final Handler h = new Handler(Looper.getMainLooper());
    private SpeechRecognizer sr;
    private boolean wake = false, oneShot = false, active = false, dead = false;
    private int gen = 0;

    public Ears(Context ctx, Callback cb) { this.ctx = ctx; this.cb = cb; }

    public void setWake(boolean on) {
        h.post(() -> {
            wake = on;
            if (on && !active) start();
            else if (!on && !oneShot) kill();
        });
    }

    public void listenOnce() {
        h.post(() -> { oneShot = true; start(); });
    }

    public void destroy() {
        h.post(() -> {
            dead = true; wake = false; oneShot = false;
            h.removeCallbacksAndMessages(null);
            kill();
        });
    }

    private void start() {
        if (dead) return;
        if (!SpeechRecognizer.isRecognitionAvailable(ctx)) { oneShot = false; cb.earState("no_recognizer"); return; }
        if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            oneShot = false; cb.earState("no_mic"); return;
        }
        kill();
        final int my = ++gen;
        sr = SpeechRecognizer.createSpeechRecognizer(ctx);
        sr.setRecognitionListener(new Listener(my));
        Intent i = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        i.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        i.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
        i.putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, ctx.getPackageName());
        active = true;
        sr.startListening(i);
    }

    /** Stops the current listening session; old sessions can no longer call back. */
    private void kill() {
        gen++;
        active = false;
        if (sr != null) {
            try { sr.destroy(); } catch (Exception ignored) { }
            sr = null;
        }
    }

    private void next(long delayMs) {
        active = false;
        oneShot = false;
        if (wake && !dead) h.postDelayed(() -> { if (wake && !active && !dead) start(); }, delayMs);
    }

    private class Listener implements RecognitionListener {
        final int my;
        Listener(int my) { this.my = my; }
        boolean live() { return my == gen; }

        @Override public void onResults(Bundle b) {
            if (!live()) return;
            boolean direct = oneShot;
            ArrayList<String> r = b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
            if (r != null && !r.isEmpty()) cb.heard(r.get(0), direct);
            else if (direct) cb.earState("didnt_catch");
            next(250);
        }

        @Override public void onError(int e) {
            if (!live()) return;
            if (oneShot) cb.earState("didnt_catch");
            long delay = (e == SpeechRecognizer.ERROR_NO_MATCH || e == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) ? 200
                    : (e == SpeechRecognizer.ERROR_RECOGNIZER_BUSY ? 1500 : 1000);
            next(delay);
        }

        @Override public void onReadyForSpeech(Bundle b) { }
        @Override public void onBeginningOfSpeech() { }
        @Override public void onRmsChanged(float v) { }
        @Override public void onBufferReceived(byte[] bytes) { }
        @Override public void onEndOfSpeech() { }
        @Override public void onPartialResults(Bundle b) { }
        @Override public void onEvent(int t, Bundle b) { }
    }
}
