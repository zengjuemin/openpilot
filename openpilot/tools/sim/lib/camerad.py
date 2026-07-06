import numpy as np

from msgq.visionipc import VisionIpcServer, VisionStreamType
from openpilot.cereal import messaging
from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

from openpilot.tools.sim.lib.common import W, H


def rgb_to_nv12(rgb):
  """Convert RGB image to NV12 (YUV420) format using BT.601 coefficients.

  Emits the Venus-aligned layout from get_nv12_info (row stride padded to 128,
  plane heights padded) because modeld reads frames assuming that layout; an
  unpadded buffer shears every row and the model sees noise."""
  h, w = rgb.shape[:2]
  r = rgb[:, :, 0].astype(np.int32)
  g = rgb[:, :, 1].astype(np.int32)
  b = rgb[:, :, 2].astype(np.int32)

  # Y plane - BT.601 coefficients (matches original OpenCL kernel)
  y = (((b * 13 + g * 65 + r * 33) + 64) >> 7) + 16
  y = np.clip(y, 0, 255).astype(np.uint8)

  # Subsample RGB for UV (2x2 box filter)
  r_sub = (r[0::2, 0::2] + r[0::2, 1::2] + r[1::2, 0::2] + r[1::2, 1::2] + 2) >> 2
  g_sub = (g[0::2, 0::2] + g[0::2, 1::2] + g[1::2, 0::2] + g[1::2, 1::2] + 2) >> 2
  b_sub = (b[0::2, 0::2] + b[0::2, 1::2] + b[1::2, 0::2] + b[1::2, 1::2] + 2) >> 2

  # U and V planes - full BT.601 coefficients (the halved 56/37/19 set washed
  # chroma to ~50%, which reads as grayscale in the UI on pastel sim scenes)
  u = np.clip((b_sub * 112 - g_sub * 74 - r_sub * 38 + 0x8080) >> 8, 0, 255).astype(np.uint8)
  v = np.clip((r_sub * 112 - g_sub * 94 - b_sub * 18 + 0x8080) >> 8, 0, 255).astype(np.uint8)

  # Pack into the padded NV12 layout modeld expects; buffer must be sent full-size
  stride, y_height, uv_height, size = get_nv12_info(w, h)
  out = np.zeros(size, dtype=np.uint8)
  y_plane = out[:stride * y_height].reshape(y_height, stride)
  y_plane[:h, :w] = y
  uv_plane = out[stride * y_height:stride * (y_height + uv_height)].reshape(uv_height, stride)
  uv_plane[:h // 2, 0:w:2] = u
  uv_plane[:h // 2, 1:w:2] = v

  return out.tobytes()


class Camerad:
  """Simulates the camerad daemon"""
  def __init__(self, dual_camera):
    self.pm = messaging.PubMaster(['roadCameraState', 'wideRoadCameraState'])

    self.frame_road_id = 0
    self.frame_wide_id = 0
    self.vipc_server = VisionIpcServer("camerad")

    stride, y_height, _, size = get_nv12_info(W, H)
    self.vipc_server.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_ROAD, 5, W, H, size, stride, stride * y_height)
    if dual_camera:
      self.vipc_server.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_WIDE_ROAD, 5, W, H, size, stride, stride * y_height)

    self.vipc_server.start_listener()

  def cam_send_yuv_road(self, yuv):
    self._send_yuv(yuv, self.frame_road_id, 'roadCameraState', VisionStreamType.VISION_STREAM_ROAD)
    self.frame_road_id += 1

  def cam_send_yuv_wide_road(self, yuv):
    self._send_yuv(yuv, self.frame_wide_id, 'wideRoadCameraState', VisionStreamType.VISION_STREAM_WIDE_ROAD)
    self.frame_wide_id += 1

  def rgb_to_yuv(self, rgb):
    """Convert RGB to NV12 YUV format."""
    assert rgb.shape == (H, W, 3), f"{rgb.shape}"
    assert rgb.dtype == np.uint8
    return rgb_to_nv12(rgb)

  def _send_yuv(self, yuv, frame_id, pub_type, yuv_type):
    eof = int(frame_id * 0.05 * 1e9)
    self.vipc_server.send(yuv_type, yuv, frame_id, eof, eof)

    dat = messaging.new_message(pub_type, valid=True)
    msg = {
      "frameId": frame_id,
      "transform": [1.0, 0.0, 0.0,
                    0.0, 1.0, 0.0,
                    0.0, 0.0, 1.0]
    }
    setattr(dat, pub_type, msg)
    self.pm.send(pub_type, dat)
