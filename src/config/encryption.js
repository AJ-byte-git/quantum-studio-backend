import crypto from 'crypto';

const ALGORITHM = 'aes-256-gcm';
const IV_LENGTH = 12; // Standard for GCM
const AUTH_TAG_LENGTH = 16;

/**
 * Encryption Utility for sensitive data (API keys, etc.)
 */
export const Encryption = {
  /**
   * Encrypts a string using AES-256-GCM.
   * Format: iv:authTag:encryptedText
   */
  encrypt(text) {
    const key = Buffer.from(process.env.ENCRYPTION_KEY, 'hex');
    if (key.length !== 32) {
      throw new Error('ENCRYPTION_KEY must be a 32-byte hex string (64 characters).');
    }

    const iv = crypto.randomBytes(IV_LENGTH);
    const cipher = crypto.createCipheriv(ALGORITHM, key, iv);

    let encrypted = cipher.update(text, 'utf8', 'hex');
    encrypted += cipher.final('hex');

    const authTag = cipher.getAuthTag().toString('hex');

    return `${iv.toString('hex')}:${authTag}:${encrypted}`;
  },

  /**
   * Decrypts a string previously encrypted with encrypt().
   */
  decrypt(cipherText) {
    const key = Buffer.from(process.env.ENCRYPTION_KEY, 'hex');
    const [ivHex, authTagHex, encrypted] = cipherText.split(':');

    if (!ivHex || !authTagHex || !encrypted) {
      throw new Error('Invalid cipher text format.');
    }

    const iv = Buffer.from(ivHex, 'hex');
    const authTag = Buffer.from(authTagHex, 'hex');
    const decipher = crypto.createDecipheriv(ALGORITHM, key, iv);

    decipher.setAuthTag(authTag);

    let decrypted = decipher.update(encrypted, 'hex', 'utf8');
    decrypted += decipher.final('utf8');

    return decrypted;
  }
};
