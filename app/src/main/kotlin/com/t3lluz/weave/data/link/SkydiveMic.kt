package com.t3lluz.weave.data.link

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder

/** One tap, one connection. Only the capture thread owns and releases the recorder. */
internal class SkydiveMic(val id: Long) {
    @Volatile var stopped = false

    @SuppressLint("MissingPermission") // The remote asks before opening the route.
    fun start(send: (ByteArray) -> Unit, failed: () -> Unit) {
        Thread({
            try {
                val channel = AudioFormat.CHANNEL_IN_MONO
                val format = AudioFormat.ENCODING_PCM_16BIT
                val size = AudioRecord.getMinBufferSize(16000, channel, format)
                val mic = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, 16000, channel, format, maxOf(size, 3200))
                try {
                    if (stopped) return@Thread
                    mic.startRecording()
                    check(mic.recordingState == AudioRecord.RECORDSTATE_RECORDING)
                    while (!stopped) {
                        // 20 ms of little-endian PCM, including the link header in the same allocation.
                        val frame = ByteArray(5 + 640)
                        val count = mic.read(frame, 5, 640)
                        check(count > 0)
                        frame[0] = LinkProtocol.MIC.toByte()
                        frame[3] = (count ushr 8).toByte()
                        frame[4] = count.toByte()
                        send(if (count == 640) frame else frame.copyOf(5 + count))
                    }
                } finally {
                    mic.release()
                }
            } catch (_: RuntimeException) {
                if (!stopped) failed()
            }
        }, "skydive-mic").start()
    }
}
