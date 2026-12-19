// Only synthetic BGRx. The first byte identifies the timestamp to expect.
#include <pipewire/pipewire.h>
#include <spa/param/video/format-utils.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { WIDTH = 16, HEIGHT = 8, STRIDE = WIDTH * 4, SIZE = STRIDE * HEIGHT };
static struct pw_stream *stream;

static void format(void *data, uint32_t id, const struct spa_pod *param)
{
    if (id != SPA_PARAM_Format || !param)
        return;
    uint8_t storage[512];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(storage, sizeof(storage));
    const struct spa_pod *params[] = {
        spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_ParamBuffers, SPA_PARAM_Buffers,
            SPA_PARAM_BUFFERS_blocks, SPA_POD_Int(1),
            SPA_PARAM_BUFFERS_size, SPA_POD_Int(SIZE),
            SPA_PARAM_BUFFERS_stride, SPA_POD_Int(STRIDE)),
        spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_ParamMeta, SPA_PARAM_Meta,
            SPA_PARAM_META_type, SPA_POD_Id(SPA_META_Header),
            SPA_PARAM_META_size, SPA_POD_Int(sizeof(struct spa_meta_header)))
    };
    if (pw_stream_update_params(stream, params, 2) < 0)
        exit(1);
}

static void process(void *data)
{
    static uint64_t seq;
    struct pw_buffer *frame = pw_stream_dequeue_buffer(stream);
    if (!frame)
        return;
    struct spa_buffer *buffer = frame->buffer;
    struct spa_meta_header *header = spa_buffer_find_meta_data(buffer, SPA_META_Header, sizeof(*header));
    struct spa_data *plane = &buffer->datas[0];
    if (!header || !plane->chunk || !plane->data || plane->maxsize < SIZE)
        exit(1);
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
        exit(1);
    int64_t t = SPA_TIMESPEC_TO_NSEC(&now);
    const int64_t pts[] = { t - 5 * SPA_NSEC_PER_SEC, SPA_TIME_INVALID, t + 5 * SPA_NSEC_PER_SEC, t };
    unsigned marker = seq % 4;
    *header = (struct spa_meta_header){ .seq = seq++, .pts = pts[marker] };
    memset(plane->data, marker, SIZE);
    *plane->chunk = (struct spa_chunk){ .size = SIZE, .stride = STRIDE };
    if (pw_stream_queue_buffer(stream, frame) < 0)
        exit(1);
}

int main(void)
{
    pw_init(NULL, NULL);
    struct pw_main_loop *loop = pw_main_loop_new(NULL);
    if (!loop)
        return 1;
    static const struct pw_stream_events events = {
        PW_VERSION_STREAM_EVENTS, .param_changed = format, .process = process
    };
    stream = pw_stream_new_simple(pw_main_loop_get_loop(loop), "synthetic",
        pw_properties_new(PW_KEY_NODE_NAME, "synthetic", PW_KEY_MEDIA_TYPE, "Video",
            PW_KEY_MEDIA_CLASS, "Video/Source", NULL), &events, NULL);
    if (!stream)
        return 1;
    uint8_t storage[512];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(storage, sizeof(storage));
    const struct spa_pod *param = spa_format_video_raw_build(&b, SPA_PARAM_EnumFormat,
        &SPA_VIDEO_INFO_RAW_INIT(.format = SPA_VIDEO_FORMAT_BGRx,
            .size = SPA_RECTANGLE(WIDTH, HEIGHT), .framerate = SPA_FRACTION(25, 1)));
    if (pw_stream_connect(stream, PW_DIRECTION_OUTPUT, PW_ID_ANY, PW_STREAM_FLAG_MAP_BUFFERS, &param, 1) < 0)
        return 1;
    return pw_main_loop_run(loop);
}
