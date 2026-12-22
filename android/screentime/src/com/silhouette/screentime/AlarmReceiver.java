package com.silhouette.screentime;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 整点到了：后台线程上传一次，再排下一个整点。 */
public final class AlarmReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        final PendingResult pending = goAsync();
        final Context app = context.getApplicationContext();
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    Uploader.uploadNow(app);
                } finally {
                    try {
                        Scheduler.scheduleNext(app);
                    } catch (Throwable ignored) {
                        // 排下一次失败也不影响这次上传
                    }
                    pending.finish();
                }
            }
        }).start();
    }
}
