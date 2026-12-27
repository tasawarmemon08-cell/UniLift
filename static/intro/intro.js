// Stops the car animation for people who prefer reduced motion.
if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
  const svg = document.querySelector('.map svg');
  if (svg) {
    svg.pauseAnimations();
    svg.setCurrentTime(3);
  }
}
