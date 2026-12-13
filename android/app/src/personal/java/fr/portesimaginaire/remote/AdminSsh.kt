package fr.portesimaginaire.remote

import android.os.SystemClock
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import com.jcraft.jsch.ChannelExec
import com.jcraft.jsch.HostKey
import com.jcraft.jsch.HostKeyRepository
import com.jcraft.jsch.Identity
import com.jcraft.jsch.JSch
import com.jcraft.jsch.UserInfo
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.Signature
import java.security.interfaces.RSAPublicKey
import java.util.Base64

internal data class AdminEndpoint(val host: String, val port: Int, val user: String, val fingerprint: String) {
    init {
        require(host.matches(Regex("[A-Za-z0-9_.:-]{1,253}")) && !host.startsWith('-')) { "Adresse SSH invalide." }
        require(port in 1..65535) { "Port SSH invalide." }
        require(user.matches(Regex("[A-Za-z0-9_.][A-Za-z0-9_.-]{0,63}"))) { "Compte SSH invalide." }
        require(fingerprint.matches(Regex("SHA256:[A-Za-z0-9+/]{43}"))) { "Saisir l’empreinte RSA SHA256 du PC." }
    }
}

internal fun hostFingerprint(key: ByteArray): String = "SHA256:" + Base64.getEncoder().withoutPadding()
    .encodeToString(MessageDigest.getInstance("SHA-256").digest(key))

private fun sshFields(vararg fields: ByteArray): ByteArray = ByteArrayOutputStream().apply {
    DataOutputStream(this).use { output ->
        fields.forEach { field ->
            output.writeInt(field.size)
            output.write(field)
        }
    }
}.toByteArray()

private class PhoneIdentity private constructor(private val entry: KeyStore.PrivateKeyEntry) : Identity {
    companion object {
        private const val alias = "story-admin-ssh"

        @Synchronized fun load(): PhoneIdentity {
            val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            if (!store.containsAlias(alias)) {
                KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_RSA, "AndroidKeyStore").apply {
                    initialize(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
                        .setKeySize(3072)
                        .setDigests(KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_SHA512)
                        .setSignaturePaddings(KeyProperties.SIGNATURE_PADDING_RSA_PKCS1)
                        .build())
                    generateKeyPair()
                }
            }
            return PhoneIdentity(store.getEntry(alias, null) as KeyStore.PrivateKeyEntry)
        }
    }

    override fun getPublicKeyBlob(): ByteArray {
        val key = entry.certificate.publicKey as RSAPublicKey
        return sshFields(algName.toByteArray(), key.publicExponent.toByteArray(), key.modulus.toByteArray())
    }

    override fun getSignature(data: ByteArray): ByteArray = getSignature(data, "rsa-sha2-256")

    override fun getSignature(data: ByteArray, algorithm: String): ByteArray {
        val digest = when (algorithm) {
            "rsa-sha2-256" -> "SHA256withRSA"
            "rsa-sha2-512" -> "SHA512withRSA"
            else -> error("Algorithme de signature SSH refusé.")
        }
        val raw = Signature.getInstance(digest).run {
            initSign(entry.privateKey)
            update(data)
            sign()
        }
        return sshFields(algorithm.toByteArray(), raw)
    }

    override fun getAlgName() = "ssh-rsa"
    override fun getName() = alias
    override fun setPassphrase(passphrase: ByteArray?) = true
    override fun isEncrypted() = false
    override fun clear() = Unit
}

internal object AdminSsh {
    private class LimitedOutput(private val target: OutputStream, private val limit: Int) : OutputStream() {
        @Volatile var received = 0
            private set
        @Volatile var exceeded = false
            private set

        override fun write(value: Int) = write(byteArrayOf(value.toByte()))

        override fun write(bytes: ByteArray, offset: Int, length: Int) {
            if (length > limit - received) {
                exceeded = true
                throw IOException("Réponse du PC trop volumineuse.")
            }
            target.write(bytes, offset, length)
            received += length
        }
    }

    fun publicKey(): String = "ssh-rsa ${Base64.getEncoder().encodeToString(PhoneIdentity.load().publicKeyBlob)} conte-admin-android"

    fun query(endpoint: AdminEndpoint, request: JSONObject): JSONObject = ByteArrayOutputStream().use { output ->
        execute(endpoint, request, output, 2 * 1024 * 1024)
        JSONObject(output.toString(Charsets.UTF_8.name()))
    }

    fun audio(endpoint: AdminEndpoint, request: JSONObject, target: File) {
        target.outputStream().use { execute(endpoint, request, it, 48 * 1024 * 1024) }
    }

    private fun execute(endpoint: AdminEndpoint, request: JSONObject, output: OutputStream, limit: Int) {
        val token = Base64.getUrlEncoder().withoutPadding().encodeToString(request.toString().toByteArray())
        require(token.length <= 4096) { "La sélection dépasse la taille maximale." }
        var hostMismatch = false
        val client = JSch().apply {
            addIdentity(PhoneIdentity.load(), null)
            hostKeyRepository = object : HostKeyRepository {
                override fun check(host: String, key: ByteArray): Int {
                    hostMismatch = hostFingerprint(key) != endpoint.fingerprint
                    return if (hostMismatch) HostKeyRepository.CHANGED else HostKeyRepository.OK
                }
                override fun add(key: HostKey?, user: UserInfo?) = Unit
                override fun remove(host: String?, type: String?) = Unit
                override fun remove(host: String?, type: String?, key: ByteArray?) = Unit
                override fun getKnownHostsRepositoryID() = "Empreinte RSA configurée"
                override fun getHostKey(): Array<HostKey> = emptyArray()
                override fun getHostKey(host: String?, type: String?): Array<HostKey> = emptyArray()
            }
        }
        val session = client.getSession(endpoint.user, endpoint.host, endpoint.port)
        session.setConfig("StrictHostKeyChecking", "yes")
        session.setConfig("PreferredAuthentications", "publickey")
        session.setConfig("server_host_key", "rsa-sha2-512,rsa-sha2-256")
        session.setConfig("PubkeyAcceptedAlgorithms", "rsa-sha2-512,rsa-sha2-256")
        session.setConfig("kex", "ecdh-sha2-nistp256,ecdh-sha2-nistp384,diffie-hellman-group14-sha256")
        val errors = ByteArrayOutputStream()
        try {
            session.connect(8_000)
            val channel = session.openChannel("exec") as ChannelExec
            try {
                val response = LimitedOutput(output, limit)
                channel.setCommand("conte-admin-v1 $token")
                channel.setInputStream(null)
                channel.setErrStream(errors)
                // Drain packets directly on the SSH receiver instead of filling the channel's pipe.
                channel.setOutputStream(response, true)
                channel.connect(8_000)
                var previous = 0
                var deadline = SystemClock.elapsedRealtime() + 55_000
                while (!channel.isClosed && !response.exceeded) {
                    val now = SystemClock.elapsedRealtime()
                    val received = response.received
                    if (received != previous) {
                        previous = received
                        deadline = now + 55_000
                    }
                    check(now < deadline) { "Le transfert SSH a cessé de progresser ($received octets reçus)." }
                    Thread.sleep(25)
                }
                check(!response.exceeded) { "Réponse du PC trop volumineuse." }
                check(channel.exitStatus == 0) {
                    errors.toString(Charsets.UTF_8.name()).trim().ifEmpty { "Le PC a interrompu la commande SSH." }
                }
            } finally {
                channel.disconnect()
            }
        } catch (failure: Exception) {
            if (hostMismatch) throw IllegalStateException("L’empreinte SSH du PC diffère de l’empreinte enregistrée.")
            if (failure.message.orEmpty().contains("Auth fail", ignoreCase = true)) {
                throw IllegalStateException("Clé refusée. Autoriser la clé publique du téléphone sur le compte SSH.")
            }
            throw failure
        } finally {
            session.disconnect()
        }
    }
}
