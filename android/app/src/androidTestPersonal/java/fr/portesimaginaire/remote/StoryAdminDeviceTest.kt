package fr.portesimaginaire.remote

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.TextView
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

    @Test fun listensWhileRefreshingDuringGeneration() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val prefs = context.getSharedPreferences("story_admin", Context.MODE_PRIVATE)
        val endpoint = runCatching {
            AdminEndpoint(prefs.getString("host", "").orEmpty(), prefs.getInt("port", 22),
                prefs.getString("user", "").orEmpty(), prefs.getString("fingerprint", "").orEmpty())
        }.getOrNull()
        assumeTrue("Panneau SSH déjà configuré requis", endpoint != null)
        val request = JSONObject().put("action", "status")
        val before = AdminSsh.query(requireNotNull(endpoint), request)
        val requiredBusy = InstrumentationRegistry.getArguments().getString("requireBusyWorker") == "true"
        if (requiredBusy) assertTrue("Une génération doit être en cours", before.getBoolean("busy"))
        val activity = instrumentation.startActivitySync(Intent(context, StoryAdminActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        try {
            fun controls() = visibleViews(activity.window.decorView).filterIsInstance<Button>()
            awaitUi(35_000) { controls().any { it.contentDescription?.startsWith("Écouter · Passage") == true } }
            instrumentation.runOnMainSync {
                val buttons = controls()
                assertTrue(buttons.first { it.text == "Actualiser" }.performClick())
                assertTrue(buttons.first { it.contentDescription?.startsWith("Écouter · Passage") == true }.performClick())
                assertTrue("Le clic Écouter est accepté pendant l’actualisation", controls().any { it.text == "Arrêter l’écoute" })
            }
            awaitUi(75_000) {
                val reading = visibleViews(activity.window.decorView).filterIsInstance<TextView>()
                    .any { it.text == "Lecture du segment sur le téléphone." }
                if (reading) controls().first { it.text == "Arrêter l’écoute" }.performClick()
                reading
            }
            val after = AdminSsh.query(endpoint, request)
            if (requiredBusy) {
                assertTrue("La génération se poursuit pendant l’écoute", after.getBoolean("busy"))
                assertEquals(before.getJSONObject("job").optString("id"), after.getJSONObject("job").optString("id"))
            }
        } finally {
            instrumentation.runOnMainSync { activity.finish() }
        }
    }

    private fun visibleViews(view: View): List<View> {
        if (view.visibility != View.VISIBLE) return emptyList()
        return listOf(view) + if (view is ViewGroup) {
            (0 until view.childCount).flatMap { visibleViews(view.getChildAt(it)) }
        } else emptyList()
    }

    private fun awaitUi(timeout: Long, condition: () -> Boolean) {
        val deadline = SystemClock.elapsedRealtime() + timeout
        var ready = false
        while (!ready && SystemClock.elapsedRealtime() < deadline) {
            InstrumentationRegistry.getInstrumentation().runOnMainSync { ready = condition() }
            if (!ready) SystemClock.sleep(50)
        }
        assertTrue("Le panneau n’a pas atteint l’état attendu", ready)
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
