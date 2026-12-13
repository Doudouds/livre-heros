package fr.portesimaginaire.remote

import android.app.Activity
import android.content.Context
import android.os.Bundle
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.DataInputStream
import java.io.File

@RunWith(AndroidJUnit4::class)
class StoryAdminDeviceTest {
    @Test fun publicKeyPersistsInAndroidKeystore() {
        val publicKey = AdminSsh.publicKey()
        assertTrue(publicKey.startsWith("ssh-rsa "))
        assertEquals(publicKey, AdminSsh.publicKey())
        InstrumentationRegistry.getInstrumentation().sendStatus(Activity.RESULT_OK, Bundle().apply {
            putString("phonePublicKey", publicKey)
        })
    }

    @Test fun readWorkerOverSsh() {
        val args = InstrumentationRegistry.getArguments()
        val host = args.getString("adminHost").orEmpty()
        assumeTrue("Worker SSH de test requis", host.isNotEmpty())
        val target = AdminEndpoint(host, args.getString("adminPort", "22").toInt(),
            args.getString("adminUser").orEmpty(), args.getString("adminFingerprint").orEmpty())
        val request = JSONObject().put("action", "status")
        val badTarget = target.copy(fingerprint = "SHA256:" + "A".repeat(43))
        val failure = runCatching { AdminSsh.query(badTarget, request) }.exceptionOrNull()
        assertTrue(failure?.message.orEmpty().contains("L’empreinte SSH du PC diffère"))
        val status = AdminSsh.query(target, request)
        val books = status.getJSONArray("books")
        assertTrue(books.length() > 0)
        val book = (0 until books.length()).map { books.getJSONObject(it).getString("id") }
            .first { it == "roi_grenouille" }
        for ((mode, count) in listOf("interactive" to 21, "automatic" to 11)) {
            val selection = JSONObject().put("action", "inventory").put("book", book).put("mode", mode)
            val catalog = AdminSsh.query(target, selection)
            val rows = catalog.getJSONArray("rows")
            val summary = catalog.getJSONObject("modes").getJSONObject(mode)
            assertEquals(count, rows.length())
            assertEquals(count, summary.getInt("total"))
            assertEquals((0 until rows.length()).count { rows.getJSONObject(it).getString("status") == "ready" },
                summary.getInt("ready"))
            val first = summary.getJSONObject("first")
            if (first.getString("status") == "ready" && mode == "automatic") {
                val context = InstrumentationRegistry.getInstrumentation().targetContext
                val wave = File.createTempFile("admin-test-", ".wav", context.cacheDir)
                try {
                    AdminSsh.audio(target, selection.put("action", "listen").put("segment", first.getString("id")), wave)
                    val signature = ByteArray(4)
                    DataInputStream(wave.inputStream()).use {
                        it.readFully(signature)
                        assertEquals("RIFF", String(signature, Charsets.US_ASCII))
                        assertEquals(wave.length(), Integer.reverseBytes(it.readInt()).toLong() + 8L)
                    }
                } finally {
                    wave.delete()
                }
            }
        }
        if (args.getString("saveAdminEndpoint") == "true") {
            val preferences = InstrumentationRegistry.getInstrumentation().targetContext
                .getSharedPreferences("story_admin", Context.MODE_PRIVATE)
            assertTrue(preferences.edit().putString("host", target.host).putInt("port", target.port)
                .putString("user", target.user).putString("fingerprint", target.fingerprint).commit())
        }
    }
}
