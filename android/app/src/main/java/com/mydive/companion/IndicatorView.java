package com.mydive.companion;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.text.TextPaint;
import android.text.TextUtils;
import android.util.AttributeSet;
import android.view.View;
import android.view.animation.LinearInterpolator;

/**
 * Mobile rendering of the desktop MyDive indicator pill: dark translucent rounded
 * card, pulsing state dot, state label/detail, action-count badge on the right and
 * a thin bottom bar for wait progress or session context fill.
 */
public final class IndicatorView extends View {
    private final TextPaint labelPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint detailPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final TextPaint badgeTextPaint = new TextPaint(Paint.ANTI_ALIAS_FLAG);
    private final Paint bgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint borderPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint haloPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint dotPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint badgeBgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint barBgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint barFillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final RectF pillRect = new RectF();
    private final RectF badgeRect = new RectF();
    private final RectF barRect = new RectF();

    private String label = "Ждёт команду";
    private String detail = "";
    private int stateColor = Color.parseColor("#4A90D9");
    private boolean pulse = false;
    private String actionsText = "";
    private float waitProgress = -1f;
    private float contextRatio = 0f;
    private float phase = 0f;
    private ValueAnimator animator;

    public IndicatorView(Context context, AttributeSet attrs) {
        super(context, attrs);
        float scaled = getResources().getDisplayMetrics().scaledDensity;

        labelPaint.setColor(Color.parseColor("#F3F6FA"));
        labelPaint.setTextSize(16.5f * scaled);
        labelPaint.setTypeface(Typeface.create(Typeface.DEFAULT, Typeface.BOLD));

        detailPaint.setColor(Color.parseColor("#AEBBCB"));
        detailPaint.setTextSize(12f * scaled);

        badgeTextPaint.setColor(Color.parseColor("#AEBBCB"));
        badgeTextPaint.setTextSize(11f * scaled);

        bgPaint.setStyle(Paint.Style.FILL);
        bgPaint.setColor(Color.argb(236, 17, 22, 31));

        borderPaint.setStyle(Paint.Style.STROKE);
        borderPaint.setStrokeWidth(dp(1f));
        borderPaint.setColor(Color.argb(45, 255, 255, 255));

        haloPaint.setStyle(Paint.Style.FILL);
        dotPaint.setStyle(Paint.Style.FILL);
        badgeBgPaint.setStyle(Paint.Style.FILL);
        badgeBgPaint.setColor(Color.argb(28, 255, 255, 255));
        barBgPaint.setStyle(Paint.Style.FILL);
        barBgPaint.setColor(Color.argb(38, 255, 255, 255));
        barFillPaint.setStyle(Paint.Style.FILL);

        setClickable(true);
        setFocusable(true);
    }

    public void setState(String label, String detail, int color, boolean pulse) {
        String cleanLabel = label == null ? "" : label.trim();
        this.label = cleanLabel.isEmpty() ? "Ждёт команду" : cleanLabel;
        this.detail = detail == null ? "" : detail.trim();
        this.stateColor = color;
        this.pulse = pulse;
        updateAnimator();
        invalidate();
    }

    public void setActions(String text) {
        actionsText = text == null ? "" : text.trim();
        invalidate();
    }

    public void setWaitProgress(float progress) {
        waitProgress = progress < 0f ? -1f : clamp(progress);
        invalidate();
    }

    public void setContextRatio(float ratio) {
        contextRatio = clamp(ratio);
        invalidate();
    }

    private void updateAnimator() {
        if (pulse && isAttachedToWindow()) {
            startAnimator();
        } else {
            stopAnimator();
        }
    }

    private void startAnimator() {
        if (animator == null) {
            animator = ValueAnimator.ofFloat(0f, 1f);
            animator.setDuration(1400L);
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
        updateAnimator();
    }

    @Override
    protected void onDetachedFromWindow() {
        stopAnimator();
        super.onDetachedFromWindow();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        float width = getWidth();
        float height = getHeight();
        if (width <= 0 || height <= 0) {
            return;
        }
        float inset = dp(1f);
        float radius = dp(22f);
        pillRect.set(inset, inset, width - inset, height - inset);
        canvas.drawRoundRect(pillRect, radius, radius, bgPaint);
        canvas.drawRoundRect(pillRect, radius, radius, borderPaint);

        float cy = (height - dp(10f)) / 2f;
        float cx = dp(20f);
        float wave = 0.5f + 0.5f * (float) Math.sin(phase * 2.0 * Math.PI);
        if (pulse) {
            haloPaint.setColor(withAlpha(stateColor, (int) (35 + 70 * wave)));
            canvas.drawCircle(cx, cy, dp(14f) + dp(3f) * wave, haloPaint);
        }
        float dotRadius = dp(7f) + (pulse ? dp(1f) * wave : 0f);
        dotPaint.setColor(stateColor);
        canvas.drawCircle(cx, cy, dotRadius, dotPaint);

        boolean hasDetail = detail != null && !detail.trim().isEmpty();
        float labelBaseline = hasDetail
                ? cy - dp(4f)
                : cy - (labelPaint.ascent() + labelPaint.descent()) / 2f;
        float detailBaseline = cy + dp(16f);

        float rightLimit = width - dp(14f);
        if (!actionsText.isEmpty()) {
            float textWidth = badgeTextPaint.measureText(actionsText);
            float badgeHeight = dp(20f);
            float badgeWidth = Math.max(dp(34f), textWidth + dp(16f));
            float badgeTop = hasDetail ? labelBaseline - dp(14f) : cy - badgeHeight / 2f;
            badgeRect.set(rightLimit - badgeWidth, badgeTop, rightLimit, badgeTop + badgeHeight);
            canvas.drawRoundRect(badgeRect, dp(10f), dp(10f), badgeBgPaint);
            float badgeTextY = badgeRect.centerY()
                    - (badgeTextPaint.ascent() + badgeTextPaint.descent()) / 2f;
            canvas.drawText(
                    actionsText,
                    badgeRect.centerX() - textWidth / 2f,
                    badgeTextY,
                    badgeTextPaint);
            rightLimit = badgeRect.left - dp(8f);
        }

        float textLeft = dp(40f);
        float maxWidth = Math.max(dp(10f), rightLimit - textLeft);
        CharSequence elidedLabel = TextUtils.ellipsize(
                label, labelPaint, maxWidth, TextUtils.TruncateAt.END);
        canvas.drawText(elidedLabel.toString(), textLeft, labelBaseline, labelPaint);
        if (hasDetail) {
            CharSequence elidedDetail = TextUtils.ellipsize(
                    detail, detailPaint, maxWidth, TextUtils.TruncateAt.END);
            canvas.drawText(elidedDetail.toString(), textLeft, detailBaseline, detailPaint);
        }

        float barX = dp(14f);
        float barRight = width - dp(14f);
        float barWidth = Math.max(0f, barRight - barX);
        float barHeight = dp(4f);
        float barTop = height - dp(10f);
        if (barWidth > 0f) {
            barRect.set(barX, barTop, barRight, barTop + barHeight);
            canvas.drawRoundRect(barRect, barHeight / 2f, barHeight / 2f, barBgPaint);
            float ratio = -1f;
            int color = Color.parseColor("#56B6F7");
            if (waitProgress >= 0f) {
                ratio = clamp(waitProgress);
            } else if (contextRatio > 0f) {
                ratio = clamp(contextRatio);
                if (ratio < 0.5f) {
                    color = Color.parseColor("#2ECC71");
                } else if (ratio < 0.75f) {
                    color = Color.parseColor("#F39C12");
                } else {
                    color = Color.parseColor("#E74C3C");
                }
            }
            if (ratio > 0f) {
                float fillWidth = Math.max(barHeight, barWidth * ratio);
                barRect.set(barX, barTop, barX + fillWidth, barTop + barHeight);
                barFillPaint.setColor(color);
                canvas.drawRoundRect(barRect, barHeight / 2f, barHeight / 2f, barFillPaint);
            }
        }
    }

    private static float clamp(float value) {
        return Math.max(0f, Math.min(1f, value));
    }

    private static int withAlpha(int color, int alpha) {
        return Color.argb(
                Math.max(0, Math.min(255, alpha)),
                Color.red(color),
                Color.green(color),
                Color.blue(color));
    }

    private float dp(float value) {
        return value * getResources().getDisplayMetrics().density;
    }
}
