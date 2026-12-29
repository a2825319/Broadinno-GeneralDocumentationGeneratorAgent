const sender = "noreply@notify.broadinno.com.tw";

// Internal container binding only. Never accept a caller-supplied link or mail body.
export async function sendRegistrationEmail(request, env) {
  if (request.method !== "POST" || new URL(request.url).pathname !== "/send") {
    return new Response(null, { status: 404 });
  }
  const data = await request.json().catch(() => null);
  if (typeof data?.email !== "string" || data.email.length > 254 ||
      !/^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9.-]+\.[a-z]{2,63}$/.test(data.email) ||
      typeof data.token !== "string" || !/^[A-Za-z0-9_-]{64}$/.test(data.token) ||
      !Number.isSafeInteger(data.ttlSeconds) || data.ttlSeconds <= 0) {
    return new Response(null, { status: 400 });
  }
  try {
    const origin = new URL(env.MEMBERSHIP_PUBLIC_ORIGIN);
    if (origin.protocol !== "https:" || origin.origin !== env.MEMBERSHIP_PUBLIC_ORIGIN) {
      return new Response(null, { status: 503 });
    }
    const link = origin.origin + "/verify-email#token=" + data.token;
    const minutes = Math.ceil(data.ttlSeconds / 60);
    const duration = minutes % 60 ? minutes + " 分鐘" : minutes / 60 + " 小時";
    const instructions = `請在 ${duration}內驗證信箱，完成後即可使用這個信箱登入。補寄後請使用最新一封信。`;
    const disclaimer = "如果你沒有申請 Broadinno 帳號，請忽略這封信，請勿轉寄驗證連結。";
    const { messageId } = await env.EMAIL.send({
      from: sender,
      to: data.email,
      subject: "驗證你的 Broadinno 會員信箱",
      text: `${instructions}\n\n驗證電子信箱\n${link}\n\n${disclaimer}`,
      html: `<!doctype html><html lang="zh-Hant"><body style="background:#f1f5f9;padding:24px 8px">
        <main style="max-width:500px;margin:auto;padding:32px;background:white;border-radius:16px;font:16px/1.7 sans-serif;color:#172b46">
        <strong style="color:#1761b4">Broadinno</strong>
        <h1 style="font-size:24px">驗證你的電子信箱</h1><p>${instructions}</p>
        <p style="margin:28px 0"><a style="background:#1559a7;color:white;padding:14px 22px;border-radius:8px;text-decoration:none" href="${link}">驗證電子信箱</a></p>
        <p style="font-size:14px">若按鈕無法開啟，請複製下方完整網址至瀏覽器。</p>
        <p style="word-break:break-all;font-size:13px">${link}</p>
        <p style="font-size:14px;color:#52667d">${disclaimer}</p></main></body></html>`,
    });
    if (messageId) return Response.json({ messageId });
  } catch {
    // Provider errors may contain addresses or message content.
  }
  return new Response(null, { status: 502 });
}
