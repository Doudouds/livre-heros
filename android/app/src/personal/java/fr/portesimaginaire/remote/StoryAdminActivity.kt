package fr.portesimaginaire.remote

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.MediaPlayer
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.View
import android.view.WindowInsets
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors

class StoryAdminActivity : Activity() {
    private val green = Color.rgb(36, 79, 73)
    private val paper = Color.rgb(246, 242, 233)
    private val ink = Color.rgb(40, 61, 56)
    private val surface = Color.rgb(255, 252, 246)
    private val handler = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()
    private val prefs by lazy { getSharedPreferences("story_admin", MODE_PRIVATE) }
    private lateinit var body: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var notice: TextView
    private var endpoint: AdminEndpoint? = null
    private var settings = true
    private var running = false
    private var foreground = false
    private var online = false
    private var status = JSONObject()
    private var inventory = JSONObject()
    private var book = ""
    private var mode = "interactive"
    private var segment = ""
    private var player: MediaPlayer? = null
    private var playbackFile: File? = null
    private val poll = object : Runnable {
        override fun run() {
            if (foreground && !settings && !running) refresh()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        endpoint = runCatching {
            AdminEndpoint(prefs.getString("host", "").orEmpty(), prefs.getInt("port", 22),
                prefs.getString("user", "").orEmpty(), prefs.getString("fingerprint", "").orEmpty())
        }.getOrNull()
        settings = endpoint == null
        book = savedInstanceState?.getString("book").orEmpty()
        mode = savedInstanceState?.getString("mode") ?: mode
        segment = savedInstanceState?.getString("segment").orEmpty()
        val root = column().apply { setBackgroundColor(paper) }
        val header = LinearLayout(this).apply { setPadding(dp(16), dp(8), dp(16), dp(5)) }
        header.addView(button("Retour") { finish() })
        header.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
        header.addView(button("Connexion SSH") { if (!running) { settings = true; render() } })
        root.addView(header)
        notice = label("", 14).apply {
            setPadding(dp(20), dp(4), dp(20), dp(4))
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            visibility = View.GONE
        }
        root.addView(notice)
        scroll = ScrollView(this).apply { isFillViewport = true }
        body = column().apply { setPadding(dp(20), dp(12), dp(20), dp(24)) }
        scroll.addView(body)
        root.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        root.setOnApplyWindowInsetsListener { view, insets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.ime())
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            } else {
                @Suppress("DEPRECATION")
                view.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop,
                    insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
            }
            insets
        }
        setContentView(root)
        render()
    }

    override fun onStart() {
        super.onStart()
        foreground = true
        if (!settings) refresh(true)
    }

    override fun onStop() {
        foreground = false
        handler.removeCallbacks(poll)
        stopListening()
        super.onStop()
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString("book", book)
        outState.putString("mode", mode)
        outState.putString("segment", segment)
        super.onSaveInstanceState(outState)
    }

    private fun render(resetScroll: Boolean = false) {
        val offset = if (resetScroll) 0 else scroll.scrollY
        body.removeAllViews()
        body.addView(label("Administration des contes", 29, heading = true))
        if (settings) connectionForm() else dashboard()
        scroll.post { scroll.scrollTo(0, offset) }
    }

    private fun connectionForm() {
        val target = endpoint
        val fields = card(body)
        val host = field(fields, "Adresse du PC fixe", target?.host.orEmpty())
        val port = field(fields, "Port SSH", (target?.port ?: 22).toString(), InputType.TYPE_CLASS_NUMBER)
        val user = field(fields, "Compte SSH", target?.user.orEmpty())
        val fingerprint = field(fields, "Empreinte RSA du PC (SHA256)", target?.fingerprint.orEmpty())
        fields.addView(button("Copier la clé publique du téléphone") {
            work("Préparation de la clé…", AdminSsh::publicKey) { publicKey ->
                getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Clé SSH publique", publicKey))
                showNotice("Clé publique copiée. Ajoute-la au compte SSH du PC fixe, puis connecte-toi.")
            }
        })
        fields.addView(button("Connecter", primary = true) {
            val candidate = runCatching {
                AdminEndpoint(host.text.toString().trim().removeSurrounding("[", "]"),
                    port.text.toString().toIntOrNull() ?: 0, user.text.toString().trim(),
                    fingerprint.text.toString().trim())
            }.getOrElse { showNotice(it.message.orEmpty()); return@button }
            work("Connexion au PC fixe…", { fetch(candidate, "", mode, null, true) }) { snapshot ->
                endpoint = candidate
                prefs.edit().putString("host", candidate.host).putInt("port", candidate.port)
                    .putString("user", candidate.user).putString("fingerprint", candidate.fingerprint).apply()
                settings = false
                applySnapshot(snapshot, true)
            }
        })
        if (target != null) fields.addView(button("Revenir au suivi") {
            if (!running) { settings = false; render(true); refresh(true) }
        })
    }

    private fun dashboard() {
        val job = status.optJSONObject("job") ?: JSONObject()
        val busy = status.optBoolean("busy")
        val pending = status.optBoolean("shutdown_pending")
        val writable = online && !busy && !pending
        val operation = card(body)
        operation.addView(label(endpoint?.host.orEmpty(), 17, heading = true))
        val jobState = job.optString("status")
        operation.addView(label(when {
            pending -> "Extinction programmée."
            busy && jobState != "running" -> "Une autre tâche utilise le PC fixe."
            jobState == "running" -> "Génération en cours"
            jobState == "succeeded" -> "Dernière tâche terminée"
            jobState == "failed" -> "Dernière tâche en échec"
            jobState == "interrupted" -> "Dernière tâche interrompue"
            jobState == "stopped" -> "Dernière tâche arrêtée"
            else -> "Aucune tâche lancée"
        }, 15))
        job.optJSONObject("progress")?.let { progress ->
            operation.addView(ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
                max = 100
                this.progress = progress.optInt("percent")
            })
            operation.addView(label(listOf("${progress.optInt("completed")}/${progress.optInt("total")} fichiers traités",
                progress.optString("current"), progress.optString("stage")).filter { it.isNotBlank() }.joinToString("\n"), 14))
        }
        if (job.optString("log").isNotBlank() || job.optString("error").isNotBlank()) {
            operation.addView(button("Ouvrir le journal") {
                AlertDialog.Builder(this).setTitle("Journal audio").setMessage(
                    listOf(job.optString("error"), job.optString("log")).filter { it.isNotBlank() }.joinToString("\n\n")
                ).setPositiveButton("Fermer", null).show()
            })
        }
        if (job.optBoolean("can_resume")) operation.addView(button("Reprendre la dernière tâche", true, writable) {
            command(request("resume").put("job", job.optString("id")))
        })
        if (jobState == "running") operation.addView(button("Arrêter la tâche", enabled = online) {
            confirm("Arrêter la tâche ?", "Les prises déjà vérifiées pourront servir à la reprise.", "Arrêter") {
                command(request("stop").put("job", job.optString("id")))
            }
        })
        operation.addView(button("Actualiser") { refresh(true) })
        operation.addView(button("Éteindre le PC fixe", enabled = writable) {
            confirm("Éteindre ${endpoint?.host} ?", "Le PC fixe s’éteindra dans une minute.", "Programmer l’extinction") {
                command(request("shutdown"))
            }
        })

        val books = status.optJSONArray("books").objects()
        if (books.isEmpty()) return
        val catalog = card(body)
        val title = books.firstOrNull { it.optString("id") == book }?.optString("title") ?: "Choisir un conte"
        catalog.addView(button(title, enabled = online) {
            choose("Conte", books.map { it.optString("title") }) { index ->
                book = books[index].optString("id")
                segment = ""; inventory = JSONObject(); render(); refresh(true)
            }
        })
        catalog.addView(button(if (mode == "automatic") "Écoute automatique" else "Jeu interactif", enabled = online) {
            choose("Mode", listOf("Jeu interactif", "Écoute automatique")) { index ->
                mode = if (index == 0) "interactive" else "automatic"
                segment = ""; inventory = JSONObject(); render(); refresh(true)
            }
        })
        if (!inventory.has("approved")) return
        if (!inventory.optBoolean("approved")) {
            catalog.addView(button("Générer les premiers audios · 2 modes", true, writable) {
                command(request("generate").put("target", "first"))
            })
            catalog.addView(button("Valider les premiers audios écoutés", enabled = writable) {
                confirm("As-tu écouté les deux premiers audios ?", "Valide après avoir écouté le début du jeu et celui de l’écoute automatique.", "Valider") {
                    command(request("approve"))
                }
            })
        } else {
            catalog.addView(button("Compléter les deux versions", true, writable) {
                command(request("generate").put("target", "both"))
            })
        }
        val rows = inventory.optJSONArray("rows").objects()
        val row = rows.firstOrNull { it.optString("id") == segment }
        catalog.addView(button(row?.let(::rowLabel) ?: "Choisir un segment", enabled = rows.isNotEmpty()) {
            choose("Segment", rows.map(::rowLabel)) { index ->
                segment = rows[index].optString("id")
                render()
            }
        })
        if (row == null) return
        val ready = row.optString("status") == "ready"
        catalog.addView(label(row.optString("reason"), 14))
        catalog.addView(button("Lire le texte du segment") {
            AlertDialog.Builder(this).setTitle("Texte du segment").setMessage(row.optString("text"))
                .setPositiveButton("Fermer", null).show()
        })
        if (ready) {
            catalog.addView(button("Écouter sur le téléphone", enabled = online) { listen() })
            catalog.addView(button("Refaire le segment", enabled = writable) {
                confirm("Refaire ce segment ?", "La version en service reste disponible jusqu’à validation de la nouvelle prise.", "Refaire") {
                    command(request("retake"))
                }
            })
            catalog.addView(button("Refaire des portions", enabled = writable) { choosePortions(row) })
        } else {
            val allowed = inventory.optBoolean("approved") || row.optInt("rank") == 1
            catalog.addView(button("Générer ce segment", enabled = writable && allowed) {
                command(request("generate").put("target", "segment"))
            })
        }
    }

    private fun choosePortions(row: JSONObject) {
        val portions = row.optJSONArray("spans").objects()
        val labels = portions.map { "${it.optString("emotion")} · ${it.optString("text")}" }
        val selected = BooleanArray(labels.size)
        AlertDialog.Builder(this).setTitle("Portions à refaire")
            .setMultiChoiceItems(labels.toTypedArray(), selected) { _, index, checked -> selected[index] = checked }
            .setNegativeButton("Annuler", null).setPositiveButton("Choisir le ton") { _, _ ->
                val spans = selected.indices.filter { selected[it] }.map { it + 1 }
                if (spans.isEmpty()) { showNotice("Sélectionne au moins une portion."); return@setPositiveButton }
                val tones = inventory.optJSONArray("tones") ?: JSONArray()
                val values = listOf(null, "default") + (0 until tones.length()).map { tones.getString(it) }
                val options = listOf("Conserver le ton actuel", "Ton du manuscrit") + values.drop(2).filterNotNull()
                choose("Ton de la reprise", options) { index ->
                    val action = request("retake").put("spans", JSONArray(spans))
                    values[index]?.let { action.put("emotion", it) }
                    command(action)
                }
            }.show()
    }

    private data class Snapshot(val status: JSONObject, val book: String, val inventory: JSONObject)

    private fun fetch(target: AdminEndpoint, selectedBook: String, selectedMode: String, previous: JSONObject?, force: Boolean): Snapshot {
        val next = AdminSsh.query(target, JSONObject().put("action", "status"))
        val known = next.optJSONArray("books").objects()
        val selection = if (known.any { it.optString("id") == selectedBook }) selectedBook else known.firstOrNull()?.optString("id").orEmpty()
        fun revision(data: JSONObject?): List<Any?> {
            val job = data?.optJSONObject("job")
            return listOf(data?.optBoolean("busy"), job?.optString("id"), job?.optString("status"),
                job?.optJSONObject("progress")?.optInt("completed"))
        }
        val catalog = if (selection.isNotEmpty() && (force || revision(previous) != revision(next))) {
            AdminSsh.query(target, JSONObject().put("action", "inventory").put("book", selection).put("mode", selectedMode))
        } else JSONObject()
        return Snapshot(next, selection, catalog)
    }

    private fun applySnapshot(snapshot: Snapshot, resetScroll: Boolean = false) {
        status = snapshot.status
        online = true
        book = snapshot.book
        if (snapshot.inventory.has("approved") || book.isEmpty()) inventory = snapshot.inventory
        showNotice("")
        render(resetScroll)
    }

    private fun refresh(force: Boolean = false) {
        val target = endpoint ?: return
        val selectedBook = book
        val selectedMode = mode
        val previous = status
        work(if (force) "Actualisation du PC fixe…" else null,
            { fetch(target, selectedBook, selectedMode, previous, force) }) { applySnapshot(it) }
    }

    private fun request(action: String) = JSONObject().put("action", action).put("book", book)
        .put("mode", mode).put("segment", segment)

    private fun command(request: JSONObject) {
        val target = endpoint ?: return
        val selectedBook = book
        val selectedMode = mode
        work("Envoi de la commande…", {
            AdminSsh.query(target, request)
            fetch(target, selectedBook, selectedMode, null, true)
        }) { applySnapshot(it) }
    }

    private fun listen() {
        val target = endpoint ?: return
        val action = request("listen")
        stopListening()
        work("Chargement du segment…", {
            val file = File.createTempFile("story-admin-", ".wav", cacheDir)
            try {
                AdminSsh.audio(target, action, file)
                file
            } catch (failure: Exception) {
                file.delete()
                throw failure
            }
        }) { file ->
            if (!foreground) { file.delete(); return@work }
            playbackFile = file
            runCatching {
                player = MediaPlayer().apply {
                    file.inputStream().use { setDataSource(it.fd) }
                    setOnPreparedListener { it.start(); showNotice("Lecture du segment sur le téléphone.") }
                    setOnCompletionListener { stopListening(); showNotice("") }
                    setOnErrorListener { _, _, _ -> stopListening(); showNotice("Impossible de lire ce WAV."); true }
                }
                player?.prepareAsync()
            }.onFailure { stopListening(); showNotice("Impossible de lire ce WAV.") }
        }
    }

    private fun stopListening() {
        player?.release()
        player = null
        playbackFile?.delete()
        playbackFile = null
    }

    private fun <T> work(message: String?, background: () -> T, done: (T) -> Unit) {
        if (running) return
        running = true
        if (message != null) showNotice(message)
        handler.removeCallbacks(poll)
        executor.execute {
            val result = runCatching(background)
            runOnUiThread {
                if (isDestroyed) {
                    (result.getOrNull() as? File)?.delete()
                    return@runOnUiThread
                }
                running = false
                result.onSuccess(done).onFailure {
                    showNotice(it.message.orEmpty().ifBlank { "Le PC fixe est inaccessible." })
                    if (!settings) { online = false; render() }
                }
                if (foreground && !settings) handler.postDelayed(poll, 6500)
            }
        }
    }

    private fun rowLabel(row: JSONObject): String {
        val state = when (row.optString("status")) {
            "ready" -> "Prêt"
            "failed" -> "En échec"
            "invalid" -> "À vérifier"
            else -> "À générer"
        }
        return "${row.optInt("rank")} · ${row.optString("variant")} · $state"
    }

    private fun choose(title: String, values: List<String>, selected: (Int) -> Unit) {
        if (running) return
        AlertDialog.Builder(this).setTitle(title).setItems(values.toTypedArray()) { _, index -> selected(index) }
            .setNegativeButton("Annuler", null).show()
    }

    private fun confirm(title: String, message: String, accept: String, action: () -> Unit) {
        if (running) return
        AlertDialog.Builder(this).setTitle(title).setMessage(message).setNegativeButton("Annuler", null)
            .setPositiveButton(accept) { _, _ -> action() }.show()
    }

    private fun showNotice(message: String) {
        notice.text = message
        notice.visibility = if (message.isBlank()) View.GONE else View.VISIBLE
    }

    private fun JSONArray?.objects(): List<JSONObject> = if (this == null) emptyList() else
        (0 until length()).mapNotNull { optJSONObject(it) }

    private fun dp(value: Int) = (resources.displayMetrics.density * value + .5f).toInt()
    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
    private fun rounded(color: Int, radius: Int) = GradientDrawable().apply { setColor(color); cornerRadius = dp(radius).toFloat() }
    private fun label(value: String, size: Int, heading: Boolean = false) = TextView(this).apply {
        text = value; textSize = size.toFloat(); setTextColor(ink)
        if (heading) typeface = Typeface.create("serif", Typeface.NORMAL)
        setPadding(0, dp(4), 0, dp(6))
    }
    private fun card(parent: LinearLayout) = column().apply {
        background = rounded(surface, 16)
        setPadding(dp(16), dp(12), dp(16), dp(12))
        parent.addView(this, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) })
    }
    private fun button(value: String, primary: Boolean = false, enabled: Boolean = true, action: () -> Unit) = Button(this).apply {
        text = value; isAllCaps = false; minHeight = dp(48); minimumHeight = dp(48)
        setTextColor(if (primary) Color.WHITE else green); isEnabled = enabled; alpha = if (enabled) 1f else .45f
        background = rounded(if (primary) green else Color.rgb(233, 238, 230), 10)
        setPadding(dp(12), dp(8), dp(12), dp(8))
        layoutParams = LinearLayout.LayoutParams(-2, -2).apply { topMargin = dp(4) }
        setOnClickListener { action() }
    }
    private fun field(parent: LinearLayout, title: String, value: String,
                      kind: Int = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD): EditText {
        val field = EditText(this).apply {
            id = View.generateViewId(); setSingleLine(); inputType = kind; setText(value)
        }
        parent.addView(label(title, 14).apply { labelFor = field.id })
        parent.addView(field, LinearLayout.LayoutParams(-1, -2))
        return field
    }
}
