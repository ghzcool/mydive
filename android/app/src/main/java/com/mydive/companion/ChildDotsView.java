package com.mydive.companion;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.util.AttributeSet;
import android.view.View;
import android.view.animation.LinearInterpolator;

import java.util.ArrayList;
import java.util.List;

/**
 * Row of pulsing colored circles above the indicator, mirroring the desktop
 * ChildSessionDotsWindow: one circle per active child session, color reflects
 * the child's current activity. Tapping the row opens the child-sessions screen.
 */
public final class ChildDotsView extends View {
    private final Paint haloPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint dotPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint ringPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final List<ChildSessionInfo> sessions = new ArrayList<>();
    private ValueAnimator animator;
    private float phase = 0f;

    public ChildDotsView(Context context, AttributeSet attrs) {
        super(context, attrs);
        haloPaint.setStyle(Paint.Style.FILL);
        dotPaint.setStyle(Paint.Style.FILL);
        ringPaint.setStyle(Paint.Style.STROKE);
        ringPaint.setStrokeWidth(dp(1.2f));
        ringPaint.setColor(Color.argb(190, 255, 255, 255));
        setClickable(true);
        setFocusable(true);
    }

    public void setSessions(List<ChildSessionInfo> items) {
        sessions.clear();
        if (items != null) {
            sessions.addAll(items);
        }
        boolean empty = sessions.isEmpty();
        setVisibility(empty ? GONE : VISIBLE);
        if (empty) {
            stopAnimator();
        } else {
            startAnimator();
        }
        invalidate();
    }

    public int sessionCount() {
        return sessions.size();
    }

    private void startAnimator() {
        if (animator == null) {
            animator = ValueAnimator.ofFloat(0f, 1f);
            animator.setDuration(1500L);
            animator.setRepeatCount(ValueAnimator.INFINITE);
            animator.setInterpolator(new LinearInterpolator());
            animator.addUpdateListener(animation -> {
                phase = (float) animation.getAnimatedValue();
                invalidate();
            });
        }
        if (!animator.isRunning()) {
            animator.start();
        }
    }

    private void stopAnimator() {
        if (animator != null) {
            animator.cancel();
            animator = null;
        }
        phase = 0f;
    }

    @Override
    protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        if (!sessions.isEmpty()) {
            startAnimator();
        }
    }

    @Override
    protected void onDetachedFromWindow() {
        stopAnimator();
        super.onDetachedFromWindow();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        if (sessions.isEmpty() || getWidth() <= 0 || getHeight() <= 0) {
            return;
        }
        float diameter = dp(14);
        float gap = dp(8);
        float available = Math.max(diameter, getWidth() - dp(8));
        int maxCount = Math.max(1, (int) Math.floor((available + gap) / (diameter + gap)));
        int count = Math.min(sessions.size(), Math.min(maxCount, 16));
        float total = count * diameter + Math.max(0, count - 1) * gap;
        float startX = Math.max(dp(4), (getWidth() - total) / 2f);
        float centerY = getHeight() / 2f;
        float wave = 0.5f + 0.5f * (float) Math.sin(phase * 2.0 * Math.PI);
        int fallback = Color.parseColor("#9B59B6");
        for (int i = 0; i < count; i++) {
            ChildSessionInfo info = sessions.get(i);
            int color = info.colorInt(fallback);
            float cx = startX + i * (diameter + gap) + diameter / 2f;
            haloPaint.setColor(Color.argb(
                    (int) (45 + 65 * wave), Color.red(color), Color.green(color), Color.blue(color)));
            canvas.drawCircle(cx, centerY, diameter / 2f + dp(3) + dp(1.5f) * wave, haloPaint);
            dotPaint.setColor(color);
            canvas.drawCircle(cx, centerY, diameter / 2f, dotPaint);
            canvas.drawCircle(cx, centerY, diameter / 2f, ringPaint);
        }
    }

    private float dp(float value) {
        return value * getResources().getDisplayMetrics().density;
    }
}
