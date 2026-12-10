document.addEventListener('submit',e=>{const b=e.submitter;if(b&&b.dataset.confirm&&!confirm(b.dataset.confirm)){e.preventDefault();return;}if(b){setTimeout(()=>{b.disabled=true;b.textContent='Выполняется…';},0);}});window.addEventListener('pageshow',()=>{document.querySelectorAll('button:disabled').forEach(b=>{b.disabled=false;});});
document.addEventListener('change',e=>{if(e.target.matches('[data-autosubmit]'))e.target.form.submit();});
document.addEventListener('click',e=>{if(e.target.closest('[data-back]'))history.back();});

function syncPublicConsent(){document.querySelectorAll("form").forEach(f=>{const m=f.querySelector("[data-public-mode]"),c=f.querySelector("[data-public-consent]");if(m&&c)c.required=m.checked&&!m.disabled;});}
document.addEventListener("change",syncPublicConsent);document.addEventListener("DOMContentLoaded",syncPublicConsent);window.addEventListener("pageshow",syncPublicConsent);

/* Flash messages appear as a toast: closable, hidden after a pause unless hovered or focused. */
const TOAST_MS=9000;
function hideToast(t){if(!t||t.classList.contains('hide'))return;t.classList.add('hide');setTimeout(()=>t.remove(),350);}
document.addEventListener('click',e=>{const b=e.target.closest('[data-toast-close]');if(b)hideToast(b.closest('[data-toast]'));});
document.addEventListener('DOMContentLoaded',()=>{document.querySelectorAll('[data-toast]').forEach(t=>{let timer=setTimeout(()=>hideToast(t),TOAST_MS);const hold=()=>clearTimeout(timer),resume=()=>{timer=setTimeout(()=>hideToast(t),TOAST_MS);};t.addEventListener('mouseenter',hold);t.addEventListener('mouseleave',resume);t.addEventListener('focusin',hold);t.addEventListener('focusout',resume);});});
