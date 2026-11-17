"""精灵窗口显示、隐藏与计时器恢复的回归。"""
from app.core.qt.qt_compat import QPixmap, Qt
from app.ui.pet_window import PetWindow


def test_sprite_window_can_resume_before_and_after_hiding(qapp, tmp_path):
    sprites = tmp_path / "sprites"
    sprites.mkdir()
    fallback = tmp_path / "fallback.png"
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.red)
    assert pixmap.save(str(fallback))
    pet = PetWindow(sprites, fallback_image=fallback)
    try:
        pet._suspend_timers()
        pet._resume_timers()
        pet.show()
        qapp.processEvents()
        assert pet.isVisible()
        pet.hide()
        qapp.processEvents()
        assert pet._frame_timer is None or not pet._frame_timer.isActive()
        pet.show()
        qapp.processEvents()
        assert pet.isVisible()
    finally:
        pet.close()
        pet.renderer.shutdown()
        pet.deleteLater()
        qapp.processEvents()
