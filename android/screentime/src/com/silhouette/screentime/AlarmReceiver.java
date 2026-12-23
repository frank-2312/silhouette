package com.silhouette.screentime;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 整点到了：**先**排下一个整点，再后台线程上传一次。 */
public final class AlarmReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        final PendingResult pending = goAsync();
        final Context app = context.getApplicationContext();
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    // 先把下一次闹钟挂上：上传途中进程被杀 / 网络卡死都不会让整条链断掉
                    try {
                        Scheduler.scheduleNext(app);
                    } catch (Throwable ignored) {
                        // 排闹钟失败不挡住这次上传
                    }
                    Uploader.uploadNow(app);
                } finally {
                    pending.finish();
                }
            }
        }).start();
    }
}
