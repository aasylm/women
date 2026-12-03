document.addEventListener('submit',e=>{const b=e.submitter;if(b&&b.dataset.confirm&&!confirm(b.dataset.confirm)){e.preventDefault();return;}if(b){setTimeout(()=>{b.disabled=true;b.textContent='Выполняется…';},0);}});window.addEventListener('pageshow',()=>{document.querySelectorAll('button:disabled').forEach(b=>{b.disabled=false;});});
document.addEventListener('change',e=>{if(e.target.matches('[data-autosubmit]'))e.target.form.submit();});
document.addEventListener('click',e=>{if(e.target.closest('[data-back]'))history.back();});

function syncPublicConsent(){document.querySelectorAll("form").forEach(f=>{const m=f.querySelector("[data-public-mode]"),c=f.querySelector("[data-public-consent]");if(m&&c)c.required=m.checked&&!m.disabled;});}
document.addEventListener("change",syncPublicConsent);document.addEventListener("DOMContentLoaded",syncPublicConsent);window.addEventListener("pageshow",syncPublicConsent);
