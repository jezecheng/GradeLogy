"""Course analytics URLs must use the signed object ID converter."""


def test_course_page_embeds_the_valid_radar_endpoint(teaching_app, client_for, route_url):
    client = client_for(2)
    page_url = route_url("course_detail", cid=10)
    radar_url = route_url("course_radar_json", cid=10)

    page = client.get(page_url)
    assert page.status_code == 200
    assert f'data-url="{radar_url}"' in page.get_data(as_text=True)
    assert "/course/10/radar.json" not in page.get_data(as_text=True)

    response = client.get(radar_url)
    assert response.status_code == 200
    assert response.get_json() == {
        "dimensions": [], "class_avg": [], "student": None, "student_name": None,
    }
