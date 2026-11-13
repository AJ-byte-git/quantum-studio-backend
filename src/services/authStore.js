/**
 * Short-lived sign-in records in Redis (V2-AUTH).
 *
 *   auth:state:<state>  { redirect, nonce?, verifier }   10 min   single use
 *   auth:code:<code>    { accessToken, refreshToken, … }  60 s    single use
 *
 * Both are read with GETDEL (Redis >= 6.2), so a record can be used once even
 * under concurrent requests. Values hold secrets (PKCE verifier, tokens): the
 * keys and values are never logged.
 */

export const STATE_TTL_SECONDS = 10 * 60;
export const CODE_TTL_SECONDS = 60;

const STATE_PREFIX = 'auth:state:';
const CODE_PREFIX = 'auth:code:';

/**
 * @param client any object with `set(key, value, { EX })` and `getDel(key)`,
 *               e.g. a connected node-redis client.
 */
export function createAuthStore(client) {
  const put = (key, value, ttl) => client.set(key, JSON.stringify(value), { EX: ttl });
  const take = async (key) => {
    const raw = await client.getDel(key);
    if (!raw) return null;
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  };

  return {
    putState: (state, record) => put(STATE_PREFIX + state, record, STATE_TTL_SECONDS),
    takeState: (state) => take(STATE_PREFIX + state),
    putCode: (code, tokens) => put(CODE_PREFIX + code, tokens, CODE_TTL_SECONDS),
    takeCode: (code) => take(CODE_PREFIX + code),
  };
}
