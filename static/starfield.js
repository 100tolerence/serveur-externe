/* Sentinel — ciel de minuit : étoiles scintillantes + étoile filante occasionnelle. */
(function () {
  var canvas = document.getElementById('starfield');
  if (!canvas) return;
  var ctx = canvas.getContext('2d');
  if (!ctx) return;

  var reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var stars = [];
  var shooting = null;
  var nextShoot = 0;
  var dpr = Math.min(window.devicePixelRatio || 1, 2);

  function resize() {
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    canvas.style.width = window.innerWidth + 'px';
    canvas.style.height = window.innerHeight + 'px';
    seed();
  }

  function seed() {
    var area = window.innerWidth * window.innerHeight;
    var count = Math.min(220, Math.max(80, Math.round(area / 9000)));
    stars = [];
    for (var i = 0; i < count; i++) {
      stars.push({
        x: Math.random() * canvas.width,
        y: Math.random() * canvas.height,
        r: (Math.random() * 1.1 + 0.35) * dpr,
        base: Math.random() * 0.5 + 0.25,
        amp: Math.random() * 0.35 + 0.15,
        speed: Math.random() * 0.9 + 0.25,
        phase: Math.random() * Math.PI * 2
      });
    }
  }

  function spawnShootingStar(now) {
    var w = canvas.width;
    var startX = Math.random() * w * 0.7 + w * 0.15;
    shooting = {
      x: startX,
      y: Math.random() * canvas.height * 0.28,
      vx: (Math.random() * 6 + 7) * dpr,
      vy: (Math.random() * 2.4 + 1.6) * dpr,
      life: 1
    };
    nextShoot = now + (Math.random() * 14000 + 9000);
  }

  function frame(now) {
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    for (var i = 0; i < stars.length; i++) {
      var s = stars[i];
      var a = reduceMotion ? s.base : s.base + Math.sin(now / 1000 * s.speed + s.phase) * s.amp;
      if (a < 0.05) a = 0.05;
      ctx.globalAlpha = a;
      ctx.fillStyle = '#dbe4ff';
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
      ctx.fill();
    }

    if (!reduceMotion) {
      if (!shooting && now > nextShoot) spawnShootingStar(now);
      if (shooting) {
        var p = shooting;
        var grad = ctx.createLinearGradient(p.x, p.y, p.x - p.vx * 9, p.y - p.vy * 9);
        grad.addColorStop(0, 'rgba(199, 210, 254, ' + (0.85 * p.life) + ')');
        grad.addColorStop(1, 'rgba(199, 210, 254, 0)');
        ctx.globalAlpha = 1;
        ctx.strokeStyle = grad;
        ctx.lineWidth = 1.4 * dpr;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(p.x, p.y);
        ctx.lineTo(p.x - p.vx * 9, p.y - p.vy * 9);
        ctx.stroke();
        p.x += p.vx;
        p.y += p.vy;
        p.life -= 0.016;
        if (p.life <= 0 || p.x > canvas.width || p.y > canvas.height) shooting = null;
      }
    }

    ctx.globalAlpha = 1;
    if (!document.hidden) requestAnimationFrame(frame);
  }

  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) requestAnimationFrame(frame);
  });

  window.addEventListener('resize', resize);
  resize();
  requestAnimationFrame(frame);
})();
